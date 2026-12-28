import { invoke } from '@tauri-apps/api/core';

export type TaskStatus = 'queued' | 'running' | 'pausing' | 'paused' | 'blocked' | 'failed' | 'cancelling' | 'cancelled' | 'completed';
export type WorkspacePlatform = 'douyin' | 'wxchannels' | 'local';
export const platformNames: Record<WorkspacePlatform, string> = { douyin: '抖音', wxchannels: '微信视频号', local: '本地视频' };

export type TaskView = {
  id: string;
  source_url: string;
  source_kind: 'video' | 'profile' | 'short' | 'local' | 'review';
  platform?: 'douyin' | 'wxchannels' | 'local';
  platform_id: string | null;
  creator_name?: string | null;
  result_version?: string | null;
  force_reanalyze?: boolean;
  reused_count?: number;
  active_model?: string | null;
  work_title?: string | null;
  active_works?: {title: string; phase: string}[];
  max_videos: number;
  status: TaskStatus;
  phase: string;
  success_count: number;
  failure_count: number;
  no_speech_count: number;
  stop_reason: string | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
};

type BackendConnection = { base_url: string; token: string };

let connection: BackendConnection | null = null;
let desktopMode = false;
let storageMigrationActive = false;

export function isStorageMigrationActive(): boolean { return storageMigrationActive; }

export async function connectBackend(): Promise<void> {
  if ('__TAURI_INTERNALS__' in window) {
    desktopMode = true;
  } else {
    const base_url = import.meta.env.VITE_BACKEND_URL;
    const token = import.meta.env.VITE_BACKEND_TOKEN;
    if (!base_url || !token) {
      throw new Error('浏览器预览没有后端凭据。请运行Tauri，或配置仅供本机开发的VITE_BACKEND_URL和VITE_BACKEND_TOKEN。');
    }
    connection = { base_url, token };
  }
  // PyInstaller takes time to initialize. Probe *our authenticated backend*, not just an open port.
  let lastError = '';
  for (let i = 0; i < 60; i++) {
    try {
      await apiRequest('/api/health');
      return;
    } catch (error) {
      lastError = String(error);
      await new Promise(resolve => setTimeout(resolve, 750));
    }
  }
  throw new Error(`本地后端未就绪：${lastError}`);
}

export async function apiRequest<T>(path: string, method = 'GET', payload?: unknown, signal?: AbortSignal): Promise<T> {
  if (desktopMode) {
    return await invoke<T>('backend_request', { path, method, body: payload ?? null });
  }
  if (!connection) throw new Error('后端连接尚未建立');
  const res = await fetch(`${connection.base_url}${path}`, {
    method,
    signal,
    cache: 'no-store',
    headers: { 'X-Analyst-Token': connection.token, 'Content-Type': 'application/json' },
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const problem = (await res.json()) as { detail?: string };
      detail = problem.detail ?? detail;
    } catch { /* status text remains */ }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export type ProgressEvent = {
  id: number;
  kind: 'ocr' | 'embedded' | 'asr' | 'status' | 'model' | 'summary' | 'timing';
  text: string;
  video_id: string;
  title: string;
  start_ms: number | null;
  end_ms: number | null;
  elapsed_ms: number;
};
export type ProgressBatch = { cursor: number; elapsed_ms?: number; reset: boolean; events: ProgressEvent[] };

export function readTaskProgress(id: string, after: number, waitMs: number, signal: AbortSignal) {
  const path = `/api/tasks/${encodeURIComponent(id)}/progress?after=${after}&wait_ms=${waitMs}`;
  return apiRequest<ProgressBatch>(path, 'GET', undefined, signal);
}

export type VideoView = {
  id: string;
  platform: string;
  platform_video_id: string;
  author_platform_id: string;
  title: string;
  source_url: string;
  processing_status: string;
  has_media?: boolean;
  media_sha256: string | null;
  source_metadata?: { collector?: string; identifier_kind?: string; author_name?: string;
    native_work_id_verified?: boolean; native_author_id_verified?: boolean };
};

export async function chooseDataDirectory(): Promise<string | null> {
  if (!desktopMode) throw new Error('请在桌面版中选择数据保存位置。');
  return await invoke<string | null>('select_data_directory');
}

export async function migrateDataDirectory(destination: string): Promise<void> {
  if (!desktopMode) throw new Error('请在桌面版中迁移数据。');
  storageMigrationActive = true;
  try { await invoke('migrate_data_directory', { destination }); }
  catch (error) { storageMigrationActive = false; throw error; }
}

export type VideoDetail = {
  video: VideoView;
  transcript_versions: string[];
  analyses: { analysis_version: string; transcript_version: string; model_id: string; created_at: string }[];
};

export type TranscriptSegment = {
  video_id: string;
  transcript_version: string;
  segment_id: number;
  start_ms: number | null;
  end_ms: number | null;
  text: string;
  model_version: string;
  source_kind?: 'asr' | 'embedded' | 'ocr' | 'caption' | 'image' | 'frame';
  asset_id?: string | null;
};

export type Evidence = {
  video_id: string;
  transcript_version: string;
  segment_id: number;
  start_ms: number | null;
  end_ms: number | null;
  source_kind?: 'asr' | 'embedded' | 'ocr' | 'caption' | 'image' | 'frame';
  asset_id?: string | null;
  source_url?: string;
  analysis_version?: string;
};

export type Statement = {
  text: string;
  speaker_role: string;
  attribution_basis: string;
  creator_identity_verified: boolean;
  evidence: Evidence[];
};

export const mechanismLabels = { hook: '为什么停下来', retention: '为什么继续看', payoff: '看完得到什么', interaction: '为什么可能互动' };
export type MechanismStage = keyof typeof mechanismLabels;
export type Propagation = {
  assessment_basis: 'content_hypothesis';
  thesis: string;
  mechanisms: {stage: MechanismStage; moment: string; audience_response: string; explanation: string; verification: string; evidence: Evidence[]}[];
  reuse: string;
  tradeoff: string;
  unassessed: MechanismStage[];
};

export type CheckDimension = 'subtitle' | 'speech_visual' | 'caption_content' | 'tone' | 'opening_ending';
export type VideoInsight = {
  audio_profile?: import('./AudioProfile').SoundProfile;
  analysis_policy?: string;
  topic_evidence?: {topic:string; evidence:Evidence[]}[];
  cross_checks?: {dimension:CheckDimension; verdict:'aligned'|'contrast'|'uncertain'; text:string; evidence:Evidence[]}[];
  edit_suggestions?: {issue:string; action:string; verification:string; evidence:Evidence[]}[];
  discussed_entities?: Statement[];
  propagation?: Propagation | null;
  analysis_basis?: 'speech' | 'visual_and_caption' | 'multimodal';
  visual_scope?: string;
  sampling?: { base_fps: number; selected_frames: number; dense_windows: number; scene_candidates_selected: number };
  visual_observations?: VisualObservation[];
  summary: string;
  summary_evidence: Evidence[];
  primary_domain: string;
  secondary_topics: string[];
  content_format: string;
  key_claims: Statement[];
  explicitly_stated_preferences: Statement[];
  provenance: 'real_model' | 'test_fixture';
};

export type ReportMeta = {
  id: string;
  task_id: string;
  report_version: string;
  evidence_version: string;
  created_at?: string;
};

export type VisualObservation = { category: string; text: string; evidence: Evidence[] };
export type AnalysisRun = {
  id: string; analysis_version: string; model_id: string; status: string; error_code: string | null;
  metrics: { requests?: number; prompt_tokens?: number; completion_tokens?: number; cached_prompt_tokens?: number;
    unreported_requests?: number; usage_reported?: boolean };
};
export const visualCategoryLabels: Record<string, string> = {
  camera_movement: '运镜', editing: '剪辑', composition: '构图', on_screen_text: '画面文字', visual_content: '画面内容',
};

export function localDate(value: string) {
  const d = new Date(/(Z|[+-]\d\d:\d\d)$/.test(value) ? value : value+'Z');
  if (Number.isNaN(d.valueOf())) return value;
  return d.toLocaleString('sv-SE',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
}

export type ReportRow = {
  labels?: string[];
  supported_works?: number;
  name: string;
  count: number;
  percentage: number;
  evidence: Evidence[];
};

export type CreatorReport = {
  patterns?: { domains: ReportRow[]; topics: ReportRow[]; formats: ReportRow[] };
  published_range?: {first:string;last:string;dated:number};
  quality?: {total:number;cited:number;rated:number;support_rate:number|null;supported:number;partial:number;unsupported:number;corrected:number;unrated:number};
  propagation_coverage?: number;
  propagation_examples?: {stage: MechanismStage; work_count: number; examples: (Propagation['mechanisms'][number] & {title: string})[]}[];
  schema_version: string;
  provenance: 'real_model' | 'test_fixture';
  summary: string;
  creator_platform_id: string;
  sample: {
    requested_limit: number;
    collected_count: number;
    analyzed_count: number;
    visual_analyzed_count?: number;
    multimodal_analyzed_count?: number;
    no_speech_visual_count?: number;
    no_speech_total_count?: number;
    failed_count: number;
    no_speech_count: number;
    unanalysed_count: number;
    stop_reason: string | null;
  };
  main_directions: ReportRow[];
  topic_tendencies: ReportRow[];
  frequently_discussed_entities: ReportRow[];
  creator_preferences_verified: Statement[];
  preferences_not_attributed_to_creator: Statement[];
  business_claim: string | null;
  visual_observations?: VisualObservation[];
};

export async function exportTextFile(path: string): Promise<void> {
  const data = await apiRequest<{ filename: string; content: string }>(path);
  const safeName = data.filename.replace(/[\\/:*?"<>|]/g, '_');
  if (desktopMode) {
    await invoke('save_export', { filename: safeName, content: data.content });
    return;
  }
  const blob = new Blob([data.content], { type: 'text/plain;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = safeName;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function selectLocalVideo(): Promise<string | null> {
  if (!desktopMode) throw new Error('本地文件选择请使用桌面应用。');
  return await invoke<string | null>('select_local_video');
}

export type RuntimeSettingsView = {
  model_provider: 'api' | 'chatgpt' | 'codex' | 'local'; CHATGPT_MODEL: string;
  LOCAL_BASE_URL: string; LOCAL_MODEL: string; LOCAL_VISION: boolean;
  asr_mode: 'follow' | 'custom' | 'local'; ASR_BASE_URL: string; ASR_MODEL: string;
  asr_api_key_configured: boolean;
  performance_mode: 'auto' | 'standard' | 'low_memory'; auto_low_memory: boolean;
  CODEX_MODEL: string; CODEX_REASONING_EFFORT: 'provider_default' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh';
  OPENAI_BASE_URL: string; OPENAI_MODEL: string; api_key_configured: boolean;
  api_key_encrypted: boolean; enable_live: boolean; cookie_file: string;
  collector_provider: 'f2' | 'browser';
  browser_background: boolean;
  enable_wxchannels: boolean; wxchannels_api_url: string; wxchannels_provider: 'yuanbao' | 'service';
  whisper_model: string; data_dir: string;
};

export type Diagnostics = {
  platform?: 'windows' | 'linux';
  ffmpeg: boolean; ffprobe: boolean; data_dir: string; agent_enabled: boolean;
  packages: { f2: string | null; 'faster-whisper': string | null };
};

export async function getDesktopMediaUrl(videoId: string): Promise<string | null> {
  if (!desktopMode) return null;
  return await invoke<string>('backend_media_url', { videoId });
}
