"""agent/loop.py: load_config với lớp ghi đè (CONFIG hoặc --config) và deep_merge."""

from __future__ import annotations

from pathlib import Path

from agent.loop import deep_merge, load_config

ROOT = Path(__file__).resolve().parent.parent


def test_deep_merge_tables_and_lists():
    base = {"llm": {"provider": "gemini", "fallback": ["a", "b"]}, "x": 1}
    over = {"llm": {"fallback": ["c"]}, "public": {"bat": True}}
    out = deep_merge(base, over)
    assert out == {
        "llm": {"provider": "gemini", "fallback": ["c"]},
        "x": 1,
        "public": {"bat": True},
    }
    assert base["llm"]["fallback"] == ["a", "b"]  # không sửa bản gốc


def test_load_config_overlay(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("CONFIG", raising=False)
    base = load_config()
    assert "public" not in base

    over = tmp_path / "over.toml"
    over.write_text('[public]\nbat = true\n[llm]\nfallback = ["gemini:x"]\n', encoding="utf-8")
    cfg = load_config(over)
    assert cfg["public"]["bat"] is True and cfg["llm"]["fallback"] == ["gemini:x"]
    assert cfg["llm"]["gemini_model"] == base["llm"]["gemini_model"]  # phần còn lại giữ nguyên

    monkeypatch.setenv("CONFIG", str(over))
    assert load_config()["public"]["bat"] is True
    monkeypatch.setenv("CONFIG", "config.toml")  # trỏ lại chính config.toml: không gộp gì thêm
    assert load_config() == base


def test_public_config_file():
    cfg = load_config(ROOT / "config.public.toml")
    assert cfg["public"]["bat"] is True
    assert cfg["llm"]["fallback"] == ["gemini:gemini-3.1-flash-lite"]  # không dùng Qwen trên CPU
    assert cfg["agent"]["tat_tool"] == ["mo_van_ban_goc"]
    assert cfg["agent"]["prompt"] == load_config()["agent"]["prompt"]


def test_public_proxy_matches_compose_gateway():
    """Gateway cố định của mạng compose phải nằm trong proxy_tin_cay của bản công khai."""
    import re

    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    gateway = re.search(r"gateway:\s*([\d.]+)", compose).group(1)
    nets = load_config(ROOT / "config.public.toml")["public"]["proxy_tin_cay"]
    assert f"{gateway}/32" in nets and "127.0.0.1/32" in nets
