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


def _save_checkpoint(
    cli,
    *items,
    operation_type=OperationType.BATCH_DELETE,
    environment="dev",
    **config,
):
    """Save a checkpoint with these items remaining and return its ID."""
    manager = CheckpointManager(cli.path / ".checkpoints")
    checkpoint = manager.create_checkpoint(
        operation_type, OperationConfig(environment, **config), list(items)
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


def test_failed_save_keeps_the_backup_a_run_was_recovered_from(cli, monkeypatch):
    checkpoint_id = _save_checkpoint(cli, "auth0|1")
    manager = CheckpointManager(cli.path / ".checkpoints")
    manager.save_checkpoint(manager.load_checkpoint(checkpoint_id))
    (cli.path / ".checkpoints" / f"{checkpoint_id}.json").write_text("{")
    recovered = manager.load_checkpoint(checkpoint_id)

    with monkeypatch.context() as patch:
        patch.setattr(
            "os.replace", lambda *_: (_ for _ in ()).throw(OSError("disk full"))
        )
        assert manager.save_checkpoint(recovered) is False

    assert manager.load_checkpoint(checkpoint_id).remaining_items == ["auth0|1"]


@pytest.mark.parametrize(("env", "answer"), [("dev", None), ("prod", "no\n")])
def test_unlink_run_that_cannot_save_its_outcome_fails(cli, monkeypatch, env, answer):
    cli.auth0 = FakeAuth0(make_user("facebook|1"))
    cli.write("s.txt", "1")

    with monkeypatch.context() as patch:
        _fail_saves(patch, after=2)  # before the search, and after its only batch
        result = cli.run("unlink-social-ids", "s.txt", env, answer=answer)

    assert result.exit_code == 1
    assert "completed!" not in result.output
    resumed = cli.run(
        "checkpoint", "resume", _saved(cli)["checkpoint_id"], answer="unlink\n"
    )
    assert resumed.exit_code == 0, resumed.output
    assert cli.auth0.users == {}


def test_checkpoint_is_marked_so_an_older_version_refuses_it(cli):
    """1.0.0 would ignore --provider and the users that were already found."""
    checkpoint_id = _save_checkpoint(cli, "auth0|1")
    path = cli.path / ".checkpoints" / f"{checkpoint_id}.json"
    path.write_text(json.dumps({**_saved(cli), "version": "1.0.0"}))
    manager = CheckpointManager(cli.path / ".checkpoints")

    old = manager.load_checkpoint(checkpoint_id)
    assert old.is_resumable()

    manager.save_checkpoint(old)
    assert _saved(cli)["version"] == "1.1.0"


def test_checkpoint_from_a_newer_version_is_refused(cli):
    checkpoint_id = _save_checkpoint(cli, "auth0|1")
    path = cli.path / ".checkpoints" / f"{checkpoint_id}.json"
    path.write_text(json.dumps({**_saved(cli), "version": "2.0.0"}))

    assert cli.run("checkpoint", "resume", checkpoint_id).exit_code == 1
    assert _saved(cli)["version"] == "2.0.0"


def _save_other_users(cli, *items):
    """Replace the users in the checkpoint file, as a second process would."""
    manager = CheckpointManager(cli.path / ".checkpoints")
    checkpoint = manager.load_checkpoint(_saved(cli)["checkpoint_id"])
    checkpoint.remaining_items = list(items)
    assert manager.save_checkpoint(checkpoint)


@pytest.mark.parametrize("new_file", [[], ["--input-file", "new.txt"]])
def test_resume_stops_if_the_checkpoint_changed_during_the_prompt(
    cli, monkeypatch, new_file
):
    """The confirmation was for the users that were in it before."""
    cli.auth0 = FakeAuth0(*(make_user(f"auth0|{n}") for n in ("OLD", "NEW", "OTHER")))
    checkpoint_id = _save_checkpoint(cli, "auth0|OLD", environment="prod")
    cli.write("new.txt", "auth0|NEW")

    def confirm(word):
        _save_other_users(cli, "auth0|OTHER")
        return True

    monkeypatch.setattr("deletepy.utils.display_utils.confirm_by_typing", confirm)

    result = cli.run("checkpoint", "resume", checkpoint_id, *new_file, answer="y\n")

    assert result.exit_code == 1
    assert "changed" in result.output
    assert len(cli.auth0.users) == 3
    assert _saved(cli)["remaining_items"] == ["auth0|OTHER"]


def test_resume_runs_only_the_users_that_were_approved(cli, monkeypatch):
    cli.auth0 = FakeAuth0(make_user("auth0|OLD"), make_user("auth0|OTHER"))
    checkpoint_id = _save_checkpoint(cli, "auth0|OLD")

    def new_token(env):
        _save_other_users(cli, "auth0|OTHER")
        return "token"

    monkeypatch.setattr("deletepy.cli.commands.get_access_token", new_token)

    cli.run("checkpoint", "resume", checkpoint_id)

    assert set(cli.auth0.users) == {"auth0|OTHER"}


@pytest.mark.parametrize(
    ("operation_type", "old", "new"),
    [
        (OperationType.EXPORT_LAST_LOGIN, "a@example.com", "b@example.com"),
        (OperationType.FETCH_EMAILS, "auth0|1", "auth0|2"),
    ],
)
def test_new_file_for_a_production_export_is_confirmed(cli, operation_type, old, new):
    cli.auth0 = FakeAuth0(make_user("auth0|2", email="b@example.com"))
    checkpoint_id = _save_checkpoint(
        cli, old, operation_type=operation_type, environment="prod", output_file="o.csv"
    )
    cli.write("new.txt", new)
    resume = ("checkpoint", "resume", checkpoint_id, "--input-file", "new.txt")

    declined = cli.run(*resume, answer="y\nn\n")

    assert "PRODUCTION" in declined.output
    assert "o.csv" in declined.output
    assert cli.auth0.calls == []
    assert _saved(cli)["remaining_items"] == [old]

    assert cli.run(*resume, answer="y\ny\n").exit_code == 0
    assert _saved(cli)["processed_items"] == [new]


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


@pytest.fixture(
    params=[
        ("export-last-login", "email"),
        ("export-last-login", "user_id"),
        ("fetch-emails", "user_id"),
    ],
    ids="-by-".join,
)
def stopped_export(request, cli, monkeypatch):
    """An export whose saves fail after the CSV got a batch more than the checkpoint."""
    command, column = request.param
    cli.auth0 = FakeAuth0(*(make_user(f"auth0|{n}") for n in range(250)))
    lines = [user[column] for user in cli.auth0.users.values()]
    for n in (75, 150):  # in the unsaved batch, whatever the batch size
        lines[n] = {"email": f"gone{n}@example.com", "user_id": f"auth0|gone{n}"}[
            column
        ]
    cli.write("u.txt", *lines)
    with monkeypatch.context() as patch:
        _fail_saves(patch, after=2)  # before the export, and after batch 1
        assert cli.run(command, "u.txt").exit_code == 1
    batch_size = _saved(cli)["progress"]["batch_size"]
    assert len(_saved(cli)["processed_items"]) == batch_size
    (output,) = cli.path.glob("*.csv")
    assert len(output.read_text().splitlines()) == 1 + 2 * batch_size
    return cli, output, _saved(cli)["checkpoint_id"]


@pytest.mark.parametrize("cut_off", [False, True])
def test_resumed_export_writes_no_row_twice(stopped_export, cut_off):
    """The last row can also be cut off, for example when the disk is full."""
    cli, output, checkpoint_id = stopped_export
    if cut_off:
        *lines, last = output.read_bytes().splitlines(keepends=True)
        output.write_bytes(b"".join(lines) + last[:3])

    result = cli.run("checkpoint", "resume", checkpoint_id)

    assert result.exit_code == 0, result.output
    lines = output.read_text().splitlines()
    assert len(lines) == 251
    assert len(set(lines)) == 251


def test_resumed_export_keeps_rows_it_did_not_write(stopped_export):
    cli, output, checkpoint_id = stopped_export
    with output.open("a", newline="") as f:
        f.write("my own note\r\n")

    result = cli.run("checkpoint", "resume", checkpoint_id)

    assert "my own note" in output.read_text().splitlines()
    assert "twice" in result.output
