"""Tests for R8 global config layer (config.app_data_dir / ensure_global_config
/ load_project_env 的全局先行-工作区覆盖语义)."""

import os
from collections.abc import Iterator

import pytest

from research_assistant.config import (
    app_config_env_path,
    build_llm_client,
    build_project_env_snapshot,
    ensure_global_config,
    get_fast_model,
    get_writing_model,
    is_dynamic_workflow_enabled,
    load_project_env,
    resolve_model,
)


@pytest.fixture(autouse=True)
def _isolate_managed_env_keys() -> Iterator[None]:
    """Ensure LLM_API_KEY / LLM_MODEL / RA_NOTE never leak out of tests."""
    keys = ("LLM_API_KEY", "LLM_MODEL", "RA_NOTE")
    saved = {key: os.environ.get(key) for key in keys}
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class TestEnsureGlobalConfig:
    def test_copies_llm_keys_up_from_workspace(self, tmp_path, isolated_appdata):
        (tmp_path / ".env").write_text(
            "LLM_API_KEY=sk-workspace-key-1\nLLM_MODEL=deepseek-chat\nOTHER_KEY=stay\n",
            encoding="utf-8",
        )

        out = ensure_global_config(tmp_path)

        assert out == app_config_env_path()
        text = out.read_text(encoding="utf-8")
        assert "LLM_API_KEY=sk-workspace-key-1" in text
        assert "LLM_MODEL=deepseek-chat" in text
        assert "OTHER_KEY" not in text  # 只上移托管四键

    def test_global_already_configured_untouched(self, tmp_path, isolated_appdata):
        global_env = app_config_env_path()
        global_env.parent.mkdir(parents=True, exist_ok=True)
        global_env.write_text("LLM_API_KEY=sk-global-1\n", encoding="utf-8")
        (tmp_path / ".env").write_text("LLM_API_KEY=sk-workspace-2\n", encoding="utf-8")

        ensure_global_config(tmp_path)

        assert "sk-global-1" in global_env.read_text(encoding="utf-8")
        assert "sk-workspace-2" not in global_env.read_text(encoding="utf-8")

    def test_no_workspace_config_noop(self, tmp_path, isolated_appdata):
        ensure_global_config(tmp_path)
        assert not app_config_env_path().exists()

    def test_idempotent_second_run(self, tmp_path, isolated_appdata):
        (tmp_path / ".env").write_text("LLM_API_KEY=sk-k\n", encoding="utf-8")
        ensure_global_config(tmp_path)
        first = app_config_env_path().read_text(encoding="utf-8")
        ensure_global_config(tmp_path)  # 全局已配置：不再追加
        assert app_config_env_path().read_text(encoding="utf-8") == first


class TestLoadProjectEnvLayering:
    def test_managed_keys_global_wins_workspace_overrides_rest(self, tmp_path, isolated_appdata, monkeypatch):
        """托管四键以全局为终局裁决；非托管键仍是工作区覆盖层获胜（缺陷 G）。"""
        global_env = app_config_env_path()
        global_env.parent.mkdir(parents=True, exist_ok=True)
        global_env.write_text(
            "LLM_API_KEY=sk-global\nLLM_MODEL=global-model\nRA_NOTE=global-note\n",
            encoding="utf-8",
        )
        (tmp_path / ".env").write_text(
            "LLM_MODEL=ws-model\nRA_NOTE=ws-note\n",
            encoding="utf-8",
        )
        for k in ("LLM_API_KEY", "LLM_MODEL", "RA_NOTE"):
            monkeypatch.delenv(k, raising=False)

        load_project_env(tmp_path)

        assert os.environ["LLM_API_KEY"] == "sk-global"
        assert os.environ["LLM_MODEL"] == "global-model"  # 托管键：全局终局裁决
        assert os.environ["RA_NOTE"] == "ws-note"  # 非托管键：工作区覆盖层获胜

    def test_empty_global_managed_key_falls_back_to_workspace(self, tmp_path, isolated_appdata, monkeypatch):
        """全局文件里托管键为空值时不强制：工作区值照常生效。"""
        global_env = app_config_env_path()
        global_env.parent.mkdir(parents=True, exist_ok=True)
        global_env.write_text("LLM_MODEL=\n", encoding="utf-8")
        (tmp_path / ".env").write_text("LLM_MODEL=ws-fallback\n", encoding="utf-8")
        monkeypatch.delenv("LLM_MODEL", raising=False)

        load_project_env(tmp_path)

        assert os.environ["LLM_MODEL"] == "ws-fallback"

    def test_stale_workspace_key_cannot_override_global(self, tmp_path, isolated_appdata, monkeypatch):
        """核心场景：设置页写入的新全局 Key 不被工作区残留旧 Key 压掉。"""
        global_env = app_config_env_path()
        global_env.parent.mkdir(parents=True, exist_ok=True)
        global_env.write_text("LLM_API_KEY=sk-new-global\n", encoding="utf-8")
        (tmp_path / ".env").write_text("LLM_API_KEY=sk-old-workspace\n", encoding="utf-8")
        monkeypatch.delenv("LLM_API_KEY", raising=False)

        load_project_env(tmp_path)

        assert os.environ["LLM_API_KEY"] == "sk-new-global"

    def test_workspace_only_config_still_works(self, tmp_path, isolated_appdata, monkeypatch):
        (tmp_path / ".env").write_text("LLM_API_KEY=sk-ws-only\n", encoding="utf-8")
        monkeypatch.delenv("LLM_API_KEY", raising=False)

        load_project_env(tmp_path)

        assert os.environ["LLM_API_KEY"] == "sk-ws-only"


class TestMigrationClearsWorkspaceResidue:
    def test_migration_removes_managed_keys_and_backs_up(self, tmp_path, isolated_appdata):
        (tmp_path / ".env").write_text(
            "LLM_API_KEY=sk-old\nLLM_MODEL=old-model\nOTHER_KEY=stay\n",
            encoding="utf-8",
        )

        ensure_global_config(tmp_path)

        text = (tmp_path / ".env").read_text(encoding="utf-8")
        assert "LLM_API_KEY" not in text  # 残留已清除，杜绝旧 Key 复活
        assert "LLM_MODEL" not in text
        assert "OTHER_KEY=stay" in text  # 非托管键不动
        backup = tmp_path / ".env.ra-migration.bak"
        assert backup.is_file()  # 首次迁移留底
        assert "sk-old" in backup.read_text(encoding="utf-8")

    def test_no_backup_when_nothing_to_migrate(self, tmp_path, isolated_appdata):
        (tmp_path / ".env").write_text("OTHER_KEY=stay\n", encoding="utf-8")

        ensure_global_config(tmp_path)

        assert not (tmp_path / ".env.ra-migration.bak").exists()
        assert "OTHER_KEY=stay" in (tmp_path / ".env").read_text(encoding="utf-8")


class TestIsolatedEnvSnapshotAndDynamicWorkflow:
    def test_is_dynamic_workflow_enabled_reads_env_mapping(self, monkeypatch):
        monkeypatch.delenv("RA_ENABLE_DYNAMIC_WORKFLOW", raising=False)
        assert is_dynamic_workflow_enabled() is False
        assert is_dynamic_workflow_enabled({"RA_ENABLE_DYNAMIC_WORKFLOW": "1"}) is True
        assert is_dynamic_workflow_enabled({"RA_ENABLE_DYNAMIC_WORKFLOW": "true"}) is True
        assert is_dynamic_workflow_enabled({"RA_ENABLE_DYNAMIC_WORKFLOW": "YES"}) is True
        assert is_dynamic_workflow_enabled({"RA_ENABLE_DYNAMIC_WORKFLOW": "false"}) is False

    def test_build_project_env_snapshot_does_not_mutate_os_environ(
        self, tmp_path, isolated_appdata, monkeypatch,
    ):
        global_env = app_config_env_path()
        global_env.parent.mkdir(parents=True, exist_ok=True)
        global_env.write_text(
            "LLM_API_KEY=sk-global\nLLM_MODEL=global-model\nRA_NOTE=global\n",
            encoding="utf-8",
        )
        ws1 = tmp_path / "ws1"
        ws2 = tmp_path / "ws2"
        ws1.mkdir()
        ws2.mkdir()
        (ws1 / ".env").write_text("RA_NOTE=ws1-note\nRA_FAST_MODEL=fast-1\n", encoding="utf-8")
        (ws2 / ".env").write_text("RA_NOTE=ws2-note\nRA_WRITING_MODEL=strong-2\n", encoding="utf-8")

        for k in ("LLM_API_KEY", "LLM_MODEL", "RA_NOTE", "RA_FAST_MODEL", "RA_WRITING_MODEL"):
            monkeypatch.delenv(k, raising=False)

        snap1 = build_project_env_snapshot(ws1)
        snap2 = build_project_env_snapshot(ws2)

        assert snap1["LLM_API_KEY"] == "sk-global"
        assert snap1["RA_NOTE"] == "ws1-note"
        assert snap2["RA_NOTE"] == "ws2-note"
        assert resolve_model(env=snap1) == "global-model"
        assert get_fast_model(env=snap1) == "fast-1"
        assert get_writing_model(env=snap2) == "strong-2"
        # Process-global os.environ remains untouched
        assert "LLM_API_KEY" not in os.environ
        assert "RA_NOTE" not in os.environ

    def test_build_llm_client_uses_env_snapshot(self, monkeypatch):
        captured: dict[str, object] = {}

        def _fake_create(**kw):
            captured.update(kw)
            return object()

        monkeypatch.setattr("research_assistant.config.create_llm_client", _fake_create)
        env = {
            "LLM_API_KEY": "sk-snap",
            "LLM_BASE_URL": "https://example.invalid/v1",
            "LLM_MODEL": "snap-model",
            "LLM_PROVIDER": "openai",
        }
        build_llm_client(env=env)
        assert captured == {
            "api_key": "sk-snap",
            "base_url": "https://example.invalid/v1",
            "model": "snap-model",
            "provider": "openai",
        }
