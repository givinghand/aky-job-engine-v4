import demo
import pytest
from cryptography.fernet import Fernet

from aky_job_engine import database as db
from aky_job_engine.pipelines import backup
from aky_job_engine.settings import Settings


def test_encrypted_backup_restores_into_a_clean_database(conn, settings, make_db, monkeypatch):
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    demo.pipeline(conn, settings)
    raw = backup.seal(backup.dump(conn))
    assert b"Demo" not in raw
    other = Settings(database_url=make_db())
    with db.connect(other) as c:
        backup.restore(c, backup.unseal(raw))
        assert demo.pipeline(c, other)["submit"]["confirmed"] == 0  # the next runner continues, it does not restart
        assert db.scalar(c, "select count(*) from applications") == 4
        with pytest.raises(RuntimeError, match="TARGET_NOT_EMPTY"):
            backup.restore(c, backup.unseal(raw))
        c.rollback()
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    with pytest.raises(RuntimeError, match="KEY_WRONG"):
        backup.unseal(raw)
