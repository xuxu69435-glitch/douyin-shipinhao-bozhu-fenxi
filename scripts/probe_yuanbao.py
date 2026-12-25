"""Experimental, model-free Yuanbao link probe using only this tool's own session.

Run with --login once, press Enter after signing in, then reuse without --login.
The desktop collector is not switched by this independent experiment.
"""
import argparse
import hashlib
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.runtime_settings import _crypt_key
from app.chatgpt_plan import private_environment
from app.browser_collector import stop_browser_process
from app.media import subprocess_options
from app.media import probe_media, media_executable
from app.wxchannels_collector import media_allowed
import httpx

root = Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--url',required=True)
parser.add_argument('--data-dir',type=Path,default=root/'.media/yuanbao-trial')
parser.add_argument('--login',action='store_true')
parser.add_argument('--download',action='store_true')
parser.add_argument('--output',type=Path)
args=parser.parse_args()
import re
if not re.fullmatch(r'https://weixin\.qq\.com/sph/[A-Za-z0-9_-]+/?',args.url):
    parser.error('Expected an HTTPS weixin.qq.com/sph share URL without query parameters')
work = args.data_dir.resolve()
work.mkdir(parents=True,exist_ok=True)
state_path = work / 'session.dpapi'
state = json.loads(_crypt_key(state_path.read_bytes(), decrypt=True)) if state_path.exists() else None
if not state and not args.login:
    parser.error('Own session is absent; run once with --login')
process = subprocess.Popen(['node',str(root / 'browser-helper/yuanbao-trial.mjs')],stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=private_environment(),**subprocess_options())
events = queue.Queue()
def reader():
    while line := process.stdout.readline(8_000_001):
        if len(line)>8_000_000:
            events.put({'ok':False,'error':'response_too_large'})
            break
        try: events.put(json.loads(line))
        except ValueError: events.put({'ok':False,'error':'invalid_helper_response'})
    events.put(None)
threading.Thread(target=reader,daemon=True).start()
def send(data):
    process.stdin.write(json.dumps(data).encode('utf8')+b'\n')
    process.stdin.flush()
send({'state':state,'url':args.url,'login':args.login})
deadline=time.monotonic()+930
login_finished=threading.Event()
def await_confirmation():
    try:
        input('Complete sign-in in the own Edge window and keep it open, then press Enter here: ')
        login_finished.set()
    except EOFError:
        events.put({'ok':False,'error':'interactive_confirmation_unavailable'})
sent=False
exit_code=1
def sealed_write(path,value):
    temporary=path.with_suffix('.tmp')
    temporary.write_bytes(_crypt_key(json.dumps(value).encode('utf8')))
    temporary.replace(path)
def verify_download(preview):
    feed=preview.get('data',{}).get('feedInfo',{})
    choices=[(feed.get('h264VideoInfo') or {}).get('videoUrl'),feed.get('videoUrl'),
        (feed.get('h265VideoInfo') or {}).get('videoUrl')]
    url=next((item for item in choices if isinstance(item,str) and media_allowed(item)),None)
    if not url: raise ValueError('media_url_unavailable')
    destination=work/'sample.mp4'
    temporary=work/'sample.part'
    digest=hashlib.sha256()
    size=0
    download_deadline=time.monotonic()+180
    try:
        with httpx.Client(follow_redirects=False,trust_env=False,timeout=35) as client:
            with client.stream('GET',url,headers={'Referer':'https://channels.weixin.qq.com/'}) as response:
                if response.status_code!=200: raise ValueError('media_http_failed')
                with temporary.open('wb') as output:
                    for chunk in response.iter_bytes(65536):
                        size+=len(chunk)
                        if size>200_000_000 or time.monotonic()>download_deadline: raise ValueError('media_limit_exceeded')
                        output.write(chunk)
                        digest.update(chunk)
        media=probe_media(temporary)
        duration=float(media.get('format',{}).get('duration','0'))
        if not 0<duration<=1800: raise ValueError('duration_unsupported')
        decoded=subprocess.run([media_executable('ffmpeg'),'-hide_banner','-loglevel','error','-nostdin','-i',str(temporary),'-f','null','-'],capture_output=True,timeout=180,**subprocess_options())
        if decoded.returncode!=0 or decoded.stderr: raise ValueError('media_decode_failed')
        temporary.replace(destination)
        return {'media_download_verified':True,'media_size_bytes':size,'media_sha256':digest.hexdigest(),
            'duration_seconds':duration,'video_codecs':[s.get('codec_name') for s in media['streams'] if s.get('codec_type')=='video'],
            'audio_present':any(s.get('codec_type')=='audio' for s in media['streams']),'full_decode_verified':True}
    finally:
        temporary.unlink(missing_ok=True)
try:
    while time.monotonic()<deadline:
        if login_finished.is_set() and not sent:
            send({'action':'finish'})
            sent=True
            print('Testing the provided share link using the own Yuanbao session.',flush=True)
        try: event=events.get(timeout=.5)
        except queue.Empty: continue
        if event is None: break
        if event.get('event')=='login_window_ready':
            print('Independent Yuanbao window ready. Complete sign-in; no Cookie copy needed.',flush=True)
            threading.Thread(target=await_confirmation,daemon=True).start()
        elif event.get('event')=='session':
            sealed_write(state_path,event['state'])
            print('Own Yuanbao session saved with Windows DPAPI.',flush=True)
        elif event.get('ok'):
            sealed_write(state_path,event.pop('state'))
            sealed_write(work/'response.dpapi',event)
            parsed=json.loads(event['parse']['text'])
            preview=json.loads(event['preview']['text']) if event.get('preview') else {}
            data=parsed.get('data') or {}
            feed=(preview.get('data') or {}).get('feedInfo') or {}
            author=(preview.get('data') or {}).get('authorInfo') or {}
            result={'kind':'real_yuanbao_own_session_probe','sample':args.url,'model_requests':0,
                'session_encryption':'Windows DPAPI','other_app_credentials_read':False,
                'parse_http_status':event['parse']['status'],'parse_code':parsed.get('code'),
                'parse_data_keys':list(data),'preview_present':bool(preview),'feed_keys':list(feed),'author_keys':list(author),
                'playable_url_present':any(feed.get(k) for k in ['videoUrl','originVideoUrl']) or any((feed.get(k) or {}).get('videoUrl') for k in ['h264VideoInfo','h265VideoInfo']),
                'media_download_verified':False,'native_author_id_available':False,'author_pagination_verified':False,
                'session_reused_without_login':not args.login,'native_work_id_verified':False}
            result['playable_url_present']=bool(result['playable_url_present'])
            if event['parse']['status']!=200 or parsed.get('code')!=0 or not result['playable_url_present']:
                result['passed']=False
            else:
                if args.download: result.update(verify_download(preview))
                result['passed']=True
                exit_code=0
            report=args.output or work/'probe.json'
            report.parent.mkdir(parents=True,exist_ok=True)
            report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
            print(json.dumps(result,ensure_ascii=True),flush=True)
            break
        else:
            sealed_write(work/'failure.dpapi',event)
            print(json.dumps({'ok':False,'error':event.get('error','helper_failed'),'stage':event.get('stage'),'error_name':event.get('error_name')}),flush=True)
            break
except Exception as error:
    safe_codes={'media_url_unavailable','media_http_failed','media_limit_exceeded','duration_unsupported','media_decode_failed'}
    failure={'ok':False,'passed':False,'failure_type':type(error).__name__,
        'failure_code':str(error) if str(error) in safe_codes else 'trial_request_or_verification_failed','model_requests':0}
    report=args.output or work/'probe.json'
    report.parent.mkdir(parents=True,exist_ok=True)
    report.write_text(json.dumps(failure,indent=2)+'\n',encoding='utf8')
    print(json.dumps(failure),flush=True)
finally:
    stop_browser_process(process)
raise SystemExit(exit_code)
