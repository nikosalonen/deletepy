"""Tests for keeping a run resumable: saving, resuming and cleaning checkpoints."""

import json

import pytest

from src.deletepy.models.checkpoint import OperationConfig, OperationType
from src.deletepy.utils.checkpoint_manager import CheckpointManager
from tests.fake_auth0 import FakeAuth0, make_user


def _saved(cli):
    """The only checkpoint file of a run, as a dict."""
    files = list((cli.path / ".checkpoints").glob("*.json"))
    assert len(files) == 1
    return json.loads(files[0].read_text())


def _save_checkpoint(cli, *items, operation_type=OperationType.BATCH_DELETE, **config):
    """Save a checkpoint with these items remaining and return its ID."""
    manager = CheckpointManager(cli.path / ".checkpoints")
    checkpoint = manager.create_checkpoint(
        operation_type, OperationConfig("dev", **config), list(items)
    )
    assert manager.save_checkpoint(checkpoint)
    return checkpoint.checkpoint_id


@pytest.fixture
def two_users(cli):
    cli.auth0 = FakeAuth0(make_user("auth0|1"), make_user("auth0|2"))
    cli.write("u.txt", "auth0|1", "auth0|2")
    return cli


def _fail_saves(monkeypatch, after):
    """Let the first ``after`` checkpoint writes succeed and fail the rest."""
    from deletepy.models.checkpoint import Checkpoint

    real_save, saves = Checkpoint.save_to_file, []

    def save(self, path):
        saves.append(path)
        if len(saves) > after:
            raise OSError("No space left on device")
        real_save(self, path)

    monkeypatch.setattr(Checkpoint, "save_to_file", save)


def test_nothing_is_deleted_when_the_first_save_fails(two_users, monkeypatch):
    _fail_saves(monkeypatch, after=0)

    result = two_users.run("users", "delete", "u.txt")

    assert result.exit_code == 1
    assert set(two_users.auth0.users) == {"auth0|1", "auth0|2"}


def test_run_stops_after_a_batch_that_could_not_be_saved(cli, monkeypatch):
    users = [f"auth0|{n}" for n in range(60)]
    cli.auth0 = FakeAuth0(*(make_user(user_id) for user_id in users))
    cli.write("u.txt", *users)
    _fail_saves(monkeypatch, after=1)

    result = cli.run("users", "delete", "u.txt")

    assert result.exit_code == 1
    assert len(cli.auth0.users) == 10, "only the first batch of 50 may run"


def test_interrupted_write_leaves_the_previous_checkpoint(cli, monkeypatch):
    checkpoint_id = _save_checkpoint(cli, "auth0|1")
    manager = CheckpointManager(cli.path / ".checkpoints")
    checkpoint = manager.load_checkpoint(checkpoint_id)
    checkpoint.remaining_items = []
    monkeypatch.setattr(
        "os.replace", lambda *_: (_ for _ in ()).throw(OSError("killed"))
    )

    assert manager.save_checkpoint(checkpoint) is False
    assert manager.load_checkpoint(checkpoint_id).remaining_items == ["auth0|1"]


def test_unreadable_checkpoint_falls_back_to_its_backup(cli):
    checkpoint_id = _save_checkpoint(cli, "auth0|1", "auth0|2")
    manager = CheckpointManager(cli.path / ".checkpoints")
    manager.save_checkpoint(manager.load_checkpoint(checkpoint_id))
    path = cli.path / ".checkpoints" / f"{checkpoint_id}.json"
    path.write_text(path.read_text()[:100])

    loaded = manager.load_checkpoint(checkpoint_id)

    assert loaded is not None
    assert loaded.remaining_items == ["auth0|1", "auth0|2"]
    assert [c.checkpoint_id for c in manager.list_checkpoints()] == [checkpoint_id]


def test_clean_failed_dry_run_deletes_nothing(cli):
    checkpoint_id = _save_checkpoint(cli, "auth0|1")
    manager = CheckpointManager(cli.path / ".checkpoints")
    checkpoint = manager.load_checkpoint(checkpoint_id)
    manager.mark_checkpoint_failed(checkpoint, "boom")
    manager.save_checkpoint(checkpoint)

    preview = cli.run("checkpoint", "clean", "--failed", "--dry-run")
    assert preview.exit_code == 0
    assert "Would delete 1 failed checkpoint" in preview.output
    assert _saved(cli)["checkpoint_id"] == checkpoint_id

    cli.run("checkpoint", "clean", "--failed")
    assert manager.list_checkpoints() == []


def test_resume_with_input_file_runs_the_users_in_that_file(cli):
    cli.auth0 = FakeAuth0(make_user("auth0|OLD"), make_user("auth0|NEW"))
    checkpoint_id = _save_checkpoint(cli, "auth0|OLD")
    cli.write("new.txt", "auth0|NEW")

    result = cli.run(
        "checkpoint", "resume", checkpoint_id, "--input-file", "new.txt", answer="y\n"
    )

    assert result.exit_code == 0, result.output
    assert "Replace the 1 remaining item with the 1 in new.txt" in result.output
    assert set(cli.auth0.users) == {"auth0|OLD"}


def test_declined_input_file_changes_nothing(cli):
    cli.auth0 = FakeAuth0(make_user("auth0|OLD"), make_user("auth0|NEW"))
    checkpoint_id = _save_checkpoint(cli, "auth0|OLD")
    cli.write("new.txt", "auth0|NEW")

    cli.run(
        "checkpoint", "resume", checkpoint_id, "--input-file", "new.txt", answer="n\n"
    )

    assert set(cli.auth0.users) == {"auth0|OLD", "auth0|NEW"}
    assert _saved(cli)["remaining_items"] == ["auth0|OLD"]


def test_empty_input_file_is_refused_on_resume(cli):
    checkpoint_id = _save_checkpoint(cli, "auth0|OLD")
    cli.write("new.txt")

    result = cli.run("checkpoint", "resume", checkpoint_id, "--input-file", "new.txt")

    assert result.exit_code == 1
    assert _saved(cli)["remaining_items"] == ["auth0|OLD"]


@pytest.mark.parametrize(
    ("command", "good", "bad"),
    [
        ("export-last-login", "a@example.com", "b@@example"),
        ("fetch-emails", "auth0|1", "a@example.com"),
    ],
)
def test_input_file_of_an_export_is_checked_on_resume(cli, command, good, bad):
    cli.auth0 = FakeAuth0(make_user("auth0|1", email="a@example.com"))
    cli.write("old.txt", good)
    cli.write("new.txt", good, bad)
    cli.auth0.intercept = lambda *_: 401
    cli.run(command, "old.txt")
    cli.auth0.intercept = lambda *_: None

    cli.run(
        "checkpoint",
        "resume",
        _saved(cli)["checkpoint_id"],
        "--input-file",
        "new.txt",
        answer="y\n",
    )

    assert _saved(cli)["processed_items"] == [good]


def test_input_file_is_refused_for_an_unlink_run(cli):
    """Users found for the old file are saved, and would still be deleted."""
    cli.auth0 = FakeAuth0(make_user("facebook|WRONG"), make_user("facebook|RIGHT"))
    cli.write("s.txt", "WRONG")
    cli.write("fixed.txt", "RIGHT")
    cli.run("unlink-social-ids", "s.txt", "prod", answer="no\n")
    saved = _saved(cli)

    result = cli.run(
        "checkpoint",
        "resume",
        saved["checkpoint_id"],
        "--input-file",
        "fixed.txt",
        answer="y\nunlink\n",
    )

    assert result.exit_code == 1
    assert "deletepy unlink-social-ids fixed.txt prod" in result.output
    assert set(cli.auth0.users) == {"facebook|WRONG", "facebook|RIGHT"}
    assert _saved(cli) == saved


def test_resuming_a_missing_checkpoint_fails(cli):
    assert cli.run("checkpoint", "resume", "batch_delete_dev_x").exit_code == 1


def test_resuming_a_finished_checkpoint_fails(two_users):
    two_users.run("users", "delete", "u.txt")

    result = two_users.run("checkpoint", "resume", _saved(two_users)["checkpoint_id"])

    assert result.exit_code == 1
    assert "completed" in result.output
