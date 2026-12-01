"""도구 자동 갱신 동작 고정 테스트. 도구 저장소를 bare 원격과 클론으로 흉내 내고 CLI로 검증한다.

실행: uv run --with pytest --with pyyaml pytest -q tests
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

CLI = Path(__file__).resolve().parent.parent / "brain.py"


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=T", *args], cwd=cwd,
                          capture_output=True, text=True, check=True).stdout.strip()


class Tool:
    """도구 저장소의 원격, 이 컴퓨터의 클론(mine), 새 버전을 올리는 개발자 클론(dev)."""

    def __init__(self, root: Path):
        self.root, self.origin, self.mine, self.dev = root, root / "tool.git", root / "mine", root / "dev"
        git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(root, "clone", "-q", str(self.origin), str(self.dev))
        self.release("v1")
        git(root, "clone", "-q", str(self.origin), str(self.mine))

    def release(self, msg):
        (self.dev / "version.txt").write_text(msg, encoding="utf-8")
        git(self.dev, "add", "-A")
        git(self.dev, "commit", "-qm", msg)
        git(self.dev, "push", "-q", "origin", "HEAD:main")

    def version(self) -> str:
        return (self.mine / "version.txt").read_text(encoding="utf-8")

    def brain(self, *args) -> subprocess.CompletedProcess:
        env = {**os.environ, "BRAIN_SELF_REPO": str(self.mine), "BRAIN_VAULTS": str(self.root / "vaults.json"),
               "XDG_CACHE_HOME": str(self.root / "cache")}
        return subprocess.run([sys.executable, str(CLI), *args], cwd=self.root, env=env, input="",
                              capture_output=True, text=True, encoding="utf-8")


@pytest.fixture
def tool(tmp_path):
    return Tool(tmp_path)


def test_session_start_pulls_a_new_release_and_says_what_changed(tool):
    tool.release("v2: 새 기능")
    r = tool.brain("sync", "pull")
    assert tool.version() == "v2: 새 기능"
    assert r.stdout == "[brain] 도구 갱신 (1개 커밋): v2: 새 기능\n"
    assert tool.brain("sync", "pull").stdout == "", "받은 뒤에는 조용하다"


def test_prompts_check_at_most_once_an_hour(tool):
    tool.brain("sync", "pull")
    tool.release("v2")
    assert tool.brain("sync", "fresh").stdout == ""
    assert tool.version() == "v1", "세션 시작에서 본 지 1시간이 안 됐다"
    (tool.mine / ".git" / "brain-last-fetch").write_text("0", encoding="utf-8")
    assert "도구 갱신" in tool.brain("sync", "fresh").stdout
    assert tool.version() == "v2"


def test_stop_hook_does_not_update(tool):
    tool.release("v2")
    tool.brain("sync", "push")
    assert tool.version() == "v1"


@pytest.mark.parametrize("local_work", ["edited", "unpushed"])
def test_local_work_on_the_tool_is_never_overwritten(tool, local_work):
    tool.release("v2")
    if local_work == "edited":
        (tool.mine / "version.txt").write_text("내가 고치는 중", encoding="utf-8")
    else:
        (tool.mine / "mine.txt").write_text("x", encoding="utf-8")
        git(tool.mine, "add", "-A")
        git(tool.mine, "commit", "-qm", "local")
    assert tool.brain("sync", "pull").stdout == ""
    assert git(tool.mine, "rev-parse", "HEAD") != git(tool.origin, "rev-parse", "main")
    r = tool.brain("update")
    assert r.returncode == 1 and "갱신하지 않음" in r.stdout


def test_disabled_auto_update_waits_for_the_update_command(tool):
    assert "끔" in tool.brain("update", "--disable").stdout
    tool.release("v2")
    tool.brain("sync", "pull")
    assert tool.version() == "v1"
    assert "받을 변경:" in tool.brain("update", "--check").stdout and tool.version() == "v1"
    r = tool.brain("update")
    assert r.stdout.startswith("도구 갱신 (1개 커밋): v2") and "자동 갱신: 끔" in r.stdout
    assert tool.version() == "v2"
    assert tool.brain("update").stdout.startswith("최신입니다")


def test_no_command_prints_the_command_list(tool):
    r = tool.brain()
    assert r.returncode == 0 and "update" in r.stdout and "review" in r.stdout
