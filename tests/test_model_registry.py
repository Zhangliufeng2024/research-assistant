"""P2-5 回归锁：模型窗口表与价格表的覆盖一致性。

两张表此前各自维护（窗口在 context.py、价格在 budget.py），匹配语义也不同
（first-match / longest-prefix），于是出现 ``gpt-4.1`` 有窗口条目（1M）却无
价格条目 → ``price_for`` 落到零价默认 → **成本恒为 0**，
``BudgetGuard.cost_cap_enforceable`` 静默退化为 False，成本上限形同虚设。

数据已收敛到 ``kernel/model_registry.py``（单一来源）。本文件不验证匹配语义
（那是 context/budget 自己的测试），只验证**覆盖一致性**：凡是有窗口条目的
模型，必须有非零价格；反过来价格表里的条目也不该是零价——任一条被改动而
另一条没跟上，这里立刻报警。
"""

import pytest

from research_assistant.kernel.budget import price_for
from research_assistant.kernel.context import window_for
from research_assistant.kernel.model_registry import (
    DEFAULT_CONTEXT_WINDOW,
    MODEL_WINDOWS,
    PRICES_USD_PER_MTOK,
)


class TestModelRegistryConsistency:
    @pytest.mark.parametrize("prefix,window", MODEL_WINDOWS)
    def test_every_window_entry_has_nonzero_price(self, prefix, window):
        price = price_for(prefix)
        assert price["input"] > 0, (
            f"模型前缀 {prefix!r} 有窗口条目但价格缺失/为零——"
            "成本会被静默计为 0，预算闸随之失效"
        )
        assert price["output"] > 0, prefix

    @pytest.mark.parametrize("prefix,price", sorted(PRICES_USD_PER_MTOK.items()))
    def test_no_zero_price_entries(self, prefix, price):
        """价格表里不允许全零条目（全零 = 没配置，等于没有这张表）。"""
        assert price["input"] > 0, prefix
        assert price["output"] > 0, prefix
        assert price["cache_read"] >= 0, prefix

    def test_regression_gpt41_cost_not_zero(self):
        """原始缺陷的定点回归：gpt-4.1 曾有窗口无价格。"""
        assert window_for("gpt-4.1") == 1_000_000
        assert price_for("gpt-4.1")["input"] > 0

    def test_unknown_model_falls_back_to_conservative_defaults(self):
        """未知名仍走保守兜底（128k 窗口 + 零价默认不变）。"""
        assert window_for("totally-unknown-model") == DEFAULT_CONTEXT_WINDOW
        # 零价兜底本身允许存在（未知模型无法计价），但已知前缀必须非零
        assert window_for("") == DEFAULT_CONTEXT_WINDOW

    def test_price_longest_prefix_still_wins(self):
        """收敛不得改变匹配语义：版本级价格优先于家族兜底。"""
        # claude-opus-5（版本级 $5）不得被 claude-opus（$15）截走
        assert price_for("claude-opus-5")["input"] == 5.0
        assert price_for("claude-opus-4-1")["input"] == 15.0

    def test_provider_prefix_stripping_and_o_series(self):
        assert window_for("openai/gpt-4.1") == 1_000_000
        assert price_for("openrouter/openai/gpt-4o")["input"] == 2.50
        for o_model in ("o1", "o3", "o3-mini", "o4-mini"):
            assert window_for(o_model) == 200_000
            assert price_for(o_model)["input"] > 0

    def test_context_window_for_honors_env_override(self, monkeypatch):
        from research_assistant.kernel.model_registry import context_window_for

        monkeypatch.delenv("RA_CONTEXT_WINDOW", raising=False)
        assert context_window_for("Atria-Dawn") == DEFAULT_CONTEXT_WINDOW

        monkeypatch.setenv("RA_CONTEXT_WINDOW", "1000000")
        assert context_window_for("Atria-Dawn") == 1_000_000
        assert window_for("Atria-Dawn") == 1_000_000

        monkeypatch.setenv("RA_CONTEXT_WINDOW", "not-a-number")
        assert context_window_for("Atria-Dawn") == DEFAULT_CONTEXT_WINDOW

    def test_fast_and_writing_model_helpers(self, monkeypatch):
        from research_assistant.config import get_fast_model, get_writing_model

        monkeypatch.delenv("RA_FAST_MODEL", raising=False)
        monkeypatch.delenv("RA_WRITING_MODEL", raising=False)
        monkeypatch.delenv("LLM_MODEL", raising=False)
        assert get_fast_model() == ""
        assert get_writing_model() == ""

        monkeypatch.setenv("LLM_MODEL", "primary-model")
        assert get_fast_model() == "primary-model"
        assert get_writing_model() == "primary-model"
        assert get_fast_model("override-default") == "override-default"

        monkeypatch.setenv("RA_FAST_MODEL", "fast-tier")
        monkeypatch.setenv("RA_WRITING_MODEL", "writing-tier")
        assert get_fast_model("override-default") == "fast-tier"
        assert get_writing_model("override-default") == "writing-tier"


# ---------------------------------------------------------------------------
# RA-CORE-16 (4)：去私有网关后，常见商业模型必须可查、可计价 → 成本上限可执行
# ---------------------------------------------------------------------------

class TestCommonModelCoverage:
    """补充常见模型条目后，registry 必须能查到窗口与价格。"""

    @pytest.mark.parametrize(
        "model,expected_window",
        [
            ("gpt-4o", 128_000),
            ("gpt-4o-mini", 128_000),
            ("claude-sonnet-4", 200_000),
            ("gemini-2.5-pro", 1_048_576),
            ("gemini-2.5-flash", 1_048_576),
        ],
    )
    def test_registry_knows_common_models(self, model, expected_window):
        assert window_for(model) == expected_window, model
        price = price_for(model)
        assert price["input"] > 0, f"{model} 缺价格条目 → 成本会恒为 0"
        assert price["output"] > 0, model

    def test_registry_lookup_by_prefix_and_provider_form(self):
        """带厂商前缀（openrouter/anthropic/…）也要能查到。"""
        assert window_for("openai/gpt-4o") == 128_000
        assert price_for("openai/gpt-4o-mini")["input"] == 0.15
        assert window_for("google/gemini-2.5-pro") == 1_048_576

    @pytest.mark.parametrize("model", ["gpt-4o", "gpt-4o-mini", "gemini-2.5-pro"])
    def test_cost_cap_is_enforceable_for_common_models(self, model):
        """价格已知 + 设了成本上限 → cost_cap_enforceable 必须为 True。"""
        from research_assistant.kernel.budget import BudgetGuard, BudgetLimits

        guard = BudgetGuard(limits=BudgetLimits(max_cost_usd=5.0), model=model)
        assert guard.cost_cap_enforceable is True, (
            f"{model} 无价格条目时成本上限会静默失效"
        )
        assert guard.snapshot()["cost_cap_enforceable"] is True

    def test_unknown_model_cost_cap_still_flagged_unenforceable(self):
        """反证：未知模型 + 成本上限时该标志为 False（告警不被掩盖）。"""
        from research_assistant.kernel.budget import BudgetGuard, BudgetLimits

        guard = BudgetGuard(
            limits=BudgetLimits(max_cost_usd=5.0), model="totally-unknown-model-xyz",
        )
        assert guard.cost_cap_enforceable is False


class TestLauncherGatewayNeutralDefaults:
    """RA-CORE-16 (4)：launcher 内置默认值必须是标准 OpenAI 兼容端点，不绑定私有网关。

    注：``tests/test_image_gen_contract.py::test_launcher_builtin_defaults`` 仍锁定
    旧的 ``apihub.agnes-ai.com`` 值（该文件不在本次改动范围内），本节作为去私有网关
    后的新口径回归锁；两处冲突应由维护者合并时以本节为准。
    """

    def test_defaults_point_to_standard_openai_endpoint(self):
        from research_assistant.launcher import DEFAULTS

        assert DEFAULTS["LLM_BASE_URL"] == "https://api.openai.com/v1"
        assert DEFAULTS["IMAGE_BASE_URL"] == "https://api.openai.com/v1"
        for key in ("LLM_BASE_URL", "IMAGE_BASE_URL", "LLM_MODEL", "IMAGE_MODEL",
                    "IMAGE_REVIEW_MODEL"):
            assert "agnes" not in DEFAULTS[key].lower(), f"{key} 仍绑定私有网关"
            assert "apihub" not in DEFAULTS[key].lower(), f"{key} 仍绑定私有网关"

    def test_default_models_are_registry_known(self):
        """默认 LLM / 审图模型必须有价格条目，否则新装即成本不可控。"""
        from research_assistant.launcher import DEFAULTS

        for key in ("LLM_MODEL", "IMAGE_REVIEW_MODEL"):
            assert price_for(DEFAULTS[key])["input"] > 0, key

    def test_saved_config_still_overrides_defaults(self, tmp_path, monkeypatch):
        """去硬编码不得覆盖用户已保存的 config.json（优先级保持不变）。"""
        import json

        from research_assistant import launcher

        cfg_dir = tmp_path / "ResearchAssistant"
        cfg_dir.mkdir(parents=True)
        saved = {
            "LLM_API_KEY": "sk-user",
            "LLM_BASE_URL": "https://my-gateway.example/v1",
            "LLM_MODEL": "my-model",
        }
        (cfg_dir / "config.json").write_text(
            json.dumps(saved), encoding="utf-8",
        )
        monkeypatch.setattr(launcher, "CONFIG_DIR", cfg_dir)
        monkeypatch.setattr(launcher, "CONFIG_FILE", cfg_dir / "config.json")

        cfg = launcher.load_config()
        assert cfg["LLM_BASE_URL"] == "https://my-gateway.example/v1"
        assert cfg["LLM_MODEL"] == "my-model"
        # 未保存的键仍由内置默认值兜底
        assert cfg["IMAGE_BASE_URL"] == launcher.DEFAULTS["IMAGE_BASE_URL"]
