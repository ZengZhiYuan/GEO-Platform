"""四个固定周期报告 Cron 注册与触发测试。"""

from __future__ import annotations

from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from app.scheduler import jobs as scheduler_jobs


def _scheduler():
    return BackgroundScheduler(timezone="Asia/Shanghai")


def test_four_periodic_jobs_registered():
    scheduler = _scheduler()
    scheduler.start()
    try:
        scheduler_jobs.register_periodic_report_jobs(scheduler)
        ids = {j.id for j in scheduler.get_jobs()}
        assert {
            "periodic_report:weekly",
            "periodic_report:monthly",
            "periodic_report:quarterly",
            "periodic_report:yearly",
        } <= ids
    finally:
        scheduler.shutdown()


def test_weekly_job_fires_monday_02_shanghai():
    scheduler = _scheduler()
    scheduler.start()
    try:
        scheduler_jobs.register_periodic_report_jobs(scheduler)
        job = scheduler.get_job("periodic_report:weekly")
        assert job is not None
        nxt = job.next_run_time
        assert nxt.hour == 2 and nxt.minute == 0
        assert nxt.weekday() == 0  # Monday
        assert str(nxt.tzinfo) in {"Asia/Shanghai", "CST"}
    finally:
        scheduler.shutdown()


def test_monthly_job_fires_first_day_03():
    scheduler = _scheduler()
    scheduler.start()
    try:
        scheduler_jobs.register_periodic_report_jobs(scheduler)
        job = scheduler.get_job("periodic_report:monthly")
        nxt = job.next_run_time
        assert nxt.day == 1 and nxt.hour == 3 and nxt.minute == 0
    finally:
        scheduler.shutdown()


def test_quarterly_job_fires_quarter_start_04():
    scheduler = _scheduler()
    scheduler.start()
    try:
        scheduler_jobs.register_periodic_report_jobs(scheduler)
        job = scheduler.get_job("periodic_report:quarterly")
        nxt = job.next_run_time
        assert nxt.day == 1 and nxt.hour == 4
        assert nxt.month in {1, 4, 7, 10}
    finally:
        scheduler.shutdown()


def test_yearly_job_fires_jan_1_05():
    scheduler = _scheduler()
    scheduler.start()
    try:
        scheduler_jobs.register_periodic_report_jobs(scheduler)
        job = scheduler.get_job("periodic_report:yearly")
        nxt = job.next_run_time
        assert nxt.month == 1 and nxt.day == 1 and nxt.hour == 5
    finally:
        scheduler.shutdown()


def test_periodic_jobs_do_not_collide_with_monitor_schedule_prefix():
    scheduler = _scheduler()
    scheduler.start()
    try:
        scheduler_jobs.register_periodic_report_jobs(scheduler)
        for job in scheduler.get_jobs():
            assert not job.id.startswith(scheduler_jobs.JOB_ID_PREFIX)
    finally:
        scheduler.shutdown()


def test_fire_callback_only_dispatches_batch_actor(monkeypatch):
    sent = []
    monkeypatch.setattr(
        scheduler_jobs.run_periodic_report_batch,
        "send",
        lambda *args, **kwargs: sent.append((args, kwargs)),
    )
    scheduler_jobs.periodic_report_fire_callback(
        "weekly", now_func=lambda: datetime(2026, 7, 26, 18, 0, tzinfo=timezone.utc)
    )
    assert len(sent) == 1
    args = sent[0][0]
    assert args[0] == "weekly"
    # 投递的是上海自然周期 [2026-07-20, 2026-07-27) 的 UTC 边界。
    assert args[1] == datetime(2026, 7, 19, 16, 0, tzinfo=timezone.utc).isoformat()
    assert args[2] == datetime(2026, 7, 26, 16, 0, tzinfo=timezone.utc).isoformat()
