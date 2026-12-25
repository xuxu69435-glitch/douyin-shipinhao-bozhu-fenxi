"""The desktop task list and the focused task must show the same work."""
from app.models import TaskRecord, TaskVideoRecord, VideoRecord


def test_work_title_and_concurrent_steps(client, auth):
    with client.app.state.session_factory.begin() as db:
        def task(kind):
            item = TaskRecord(input_text="test_fixture", platform="douyin", source_kind=kind,
                              source_url="test_fixture", status="running", max_videos=10)
            db.add(item)
            db.flush()
            return item.id

        single, profile = task("video"), task("profile")
        for i, (phase, platform) in enumerate([("music","douyin"), ("model_analysis","douyin"),
                                                ("subtitle_track","wxchannels")]):
            video = VideoRecord(platform=platform, platform_video_id=str(i), title=f"作品{i}",
                                author_platform_id="test_fixture",source_url="test_fixture")
            db.add(video)
            db.flush()
            for key in ([single,profile] if i==0 else [profile]):
                db.add(TaskVideoRecord(task_id=key,video_id=video.id,status="running",phase=phase))
    records = {item["id"]:item for item in client.get("/api/tasks",headers=auth).json()}
    one=client.get("/api/tasks/"+single,headers=auth).json()
    assert one["work_title"]==records[single]["work_title"]=="作品0"
    assert not one["active_works"] and not records[profile]["work_title"]
    assert records[profile]["active_works"]==[{"title":"作品0","phase":"music"},
                                             {"title":"作品1","phase":"model_analysis"}]
