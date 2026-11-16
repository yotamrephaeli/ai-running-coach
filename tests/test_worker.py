from cryptography.fernet import Fernet


def test_garmin_sync_runs_at_startup_and_every_six_hours(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("ENCRYPTION_KEYS", Fernet.generate_key().decode())
    from coach.workers.main import WorkerSettings

    sync, weekly = WorkerSettings.cron_jobs
    assert sync.run_at_startup is True
    assert sync.hour == {0, 6, 12, 18}
    assert weekly.weekday == "sun"
