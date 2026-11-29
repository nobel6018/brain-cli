"""repo를 원격 이름(owner/name)으로 가리키는 동작 고정 테스트.

홈 폴더를 임시 폴더로 바꾸고, bare 원격을 GitHub 주소로 보이게 insteadOf로 이어 클론 위치 찾기를 검증한다.
실행: uv run --with pytest --with pyyaml pytest -q tests
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CLI = Path(__file__).resolve().parent.parent / "brain.py"
SLUG = "example-org/api"
HTTPS, SSH = f"https://github.com/{SLUG}.git", f"git@github.com:{SLUG}.git"


def git(cwd, *args, check=True):
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=T", *args], cwd=cwd,
                          capture_output=True, text=True, check=check)


def source(repo: str, commit: str, path="docs/a.md") -> str:
    return (f"---\ntitle: api {path}\ntype: Source\ndescription: 요약\norigin: repo\nrepo: {repo}\n"
            f"path: {path}\ncommit: {commit}\n---\n\n- 요약\n")


class Machine:
    """임시 홈 하나. 공유 vault(team), 개인 vault(mine), GitHub 주소로 보이는 코드 repo 원격과 동료 클론."""

    def __init__(self, root: Path):
        self.root, self.home = root, root / "home"
        self.origin, self.peer = root / "remotes" / "api.git", root / "peer"
        self.origin.parent.mkdir(parents=True)
        git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(root, "clone", "-q", str(self.origin), str(self.peer))
        self.write(self.peer / "docs" / "a.md", "# a\n처음\n")
        git(self.peer, "add", "-A")
        git(self.peer, "commit", "-qm", "init")
        git(self.peer, "push", "-q", "origin", "main")
        self.first = git(self.peer, "rev-parse", "--short", "HEAD").stdout.strip()
        self.vaults = {}
        for name, shared in (("team", True), ("mine", False)):
            v = self.home / "vaults" / name
            git(root, "init", "-q", "-b", "main", str(v))
            self.write(v / ".brain" / "config.json", json.dumps({"name": name, "scope": "시험", "shared": shared}))
            self.vaults[name] = v
        self.config = self.home / ".config" / "brain"
        self.write(self.config / "vaults.json", json.dumps(
            {"vaults": [{"name": n, "path": str(p), "remote": ""} for n, p in self.vaults.items()]}))
        self.write(self.config / "review.json", json.dumps({"since": "2000-01-01T00:00:00"}))

    @staticmethod
    def write(p: Path, text: str):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def clone(self, rel: str, url=HTTPS) -> Path:
        """원격 주소가 url인 클론. 실제로는 insteadOf로 임시 bare 원격에서 받는다."""
        d = self.home / rel
        git(self.root, "-c", f"url.{self.origin}.insteadOf={url}", "clone", "-q", url, str(d))
        git(d, "config", f"url.{self.origin}.insteadOf", url)
        return d

    def note(self, vault: str, rel: str, text: str) -> Path:
        p = self.vaults[vault] / rel
        self.write(p, text)
        return p

    def peer_push(self, text="# a\n바뀜\n", msg="docs: a 고침 (#7)"):
        self.write(self.peer / "docs" / "a.md", text)
        git(self.peer, "commit", "-qam", msg)
        git(self.peer, "push", "-q", "origin", "main")

    def brain(self, *args, stdin="") -> subprocess.CompletedProcess:
        env = {**os.environ, "HOME": str(self.home), "BRAIN_VAULTS": str(self.config / "vaults.json"),
               "XDG_CACHE_HOME": str(self.root / "cache"), "BRAIN_PROJECTS": str(self.root / "projects")}
        return subprocess.run([sys.executable, str(CLI), *args], cwd=self.root, env=env, input=stdin,
                              capture_output=True, text=True, encoding="utf-8")

    def lint(self) -> list[str]:
        return self.brain("lint").stdout.splitlines()

    def cached(self) -> dict:
        p = self.config / "repos.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def pending(self) -> list[dict]:
        return json.loads(self.brain("review").stdout)["candidates"]


@pytest.fixture
def m(tmp_path):
    return Machine(tmp_path)


def stale(lines) -> list[str]:
    return [line for line in lines if "번 바뀜" in line]


# 찾기

@pytest.mark.parametrize("url", [HTTPS, SSH, f"https://github.com/{SLUG}", f"ssh://git@github.com/{SLUG}.git"])
def test_lint_finds_a_clone_anywhere_under_home_by_its_origin(m, url):
    clone = m.clone("work/api", url)
    m.note("team", "sources/api--a.md", source(SLUG, m.first))
    m.peer_push()
    assert len(stale(m.lint())) == 1
    assert m.cached() == {SLUG: "~/work/api"}
    assert "바뀜" not in (clone / "docs" / "a.md").read_text(), "내 클론은 pull하지 않는다"


def test_review_scan_finds_the_merge_through_a_clone_at_another_path(m):
    m.clone("code/elsewhere", SSH)
    m.note("team", "sources/api--a.md", source(SLUG, m.first))
    m.peer_push()
    m.brain("review", "--scan")
    [c] = m.pending()
    assert (c["kind"], c["note"], c["prs"]) == ("update", "sources/api--a.md", ["#7"])


def test_repo_missing_here_is_skipped_quietly_and_found_on_a_later_run(m):
    m.note("team", "sources/api--a.md", source(SLUG, m.first))
    m.peer_push()
    out = m.lint()
    assert stale(out) == [] and not any("api--a" in line for line in out)
    m.brain("review", "--scan")
    assert m.pending() == []
    m.clone("later/api")
    assert len(stale(m.lint())) == 1


def test_moved_clone_is_found_again(m):
    first = m.clone("old/api")
    m.note("team", "sources/api--a.md", source(SLUG, m.first))
    m.lint()
    shutil.move(str(first), str(m.home / "new" / "api"))
    m.peer_push()
    assert len(stale(m.lint())) == 1 and m.cached()[SLUG] == "~/new/api"


def test_cached_path_whose_origin_changed_is_not_used(m):
    m.clone("a/api")
    m.note("team", "sources/api--a.md", source(SLUG, m.first))
    m.lint()
    git(m.home / "a" / "api", "remote", "set-url", "origin", "https://github.com/someone/fork.git")
    m.peer_push()
    assert stale(m.lint()) == []
    assert f"{SLUG}\t-\t없음" in m.brain("repo", "list").stdout


def test_repo_set_points_at_a_clone_outside_the_search_roots_and_list_shows_it(m):
    deep = m.clone("deep/nested/dir/api")
    m.note("team", "sources/api--a.md", source(SLUG, m.first))
    assert f"{SLUG}\t-\t없음" in m.brain("repo", "list").stdout
    assert m.brain("repo", "set", SLUG, str(deep)).returncode == 0
    assert f"{SLUG}\t~/deep/nested/dir/api\t찾음" in m.brain("repo", "list").stdout
    m.peer_push()
    assert len(stale(m.lint())) == 1


def test_repo_set_refuses_a_clone_of_another_remote(m):
    other = m.clone("x/other", "https://github.com/example-org/other.git")
    r = m.brain("repo", "set", SLUG, str(other))
    assert r.returncode == 1 and "example-org/other" in r.stdout and m.cached() == {}


def test_old_home_paths_are_still_read(m):
    m.clone("src/api")
    m.note("team", "sources/tilde.md", source("~/src/api", m.first))
    m.note("mine", "sources/abs.md", source(str(m.home / "src" / "api"), m.first))
    m.note("mine", "sources/rel.md", source("src/api", m.first))
    m.peer_push()
    assert len(stale(m.lint())) == 3


def test_hook_sync_does_not_look_for_clones(m):
    m.clone("work/api")
    m.note("team", "sources/api--a.md", source(SLUG, m.first))
    m.brain("review", "--disable")
    assert m.brain("sync", "fresh", stdin='{"session_id": "s1"}').returncode == 0
    assert m.cached() == {}


# migrate

def test_migrate_lists_by_default_and_rewrites_only_with_write(m):
    m.clone("src/api", SSH)
    local = m.home / "local-only"
    git(m.root, "init", "-q", str(local))
    a = m.note("team", "sources/api--a.md", source("~/src/api", m.first))
    b = m.note("mine", "sources/local.md", source("~/local-only", m.first))
    c = m.note("mine", "sources/gone.md", source("~/gone/repo", m.first))
    before = {p: p.read_text() for p in (a, b, c)}
    out = m.brain("repo", "migrate").stdout
    assert "team/sources/api--a.md\t~/src/api -> example-org/api" in out
    assert "mine/sources/local.md\t~/local-only\t그대로 (origin 없음)" in out
    assert "mine/sources/gone.md\t~/gone/repo\t그대로 (이 컴퓨터에 클론 없음)" in out
    assert {p: p.read_text() for p in (a, b, c)} == before and m.cached() == {}
    m.brain("repo", "migrate", "--write")
    assert "\nrepo: example-org/api\npath: docs/a.md\n" in a.read_text()
    assert a.read_text().replace("example-org/api", "~/src/api") == before[a], "repo 줄만 바뀐다"
    assert b.read_text() == before[b] and c.read_text() == before[c]
    assert m.cached() == {SLUG: "~/src/api"}
    assert "바꿀 것 (--write로 씀) 0개" in m.brain("repo", "migrate").stdout
    m.peer_push()
    assert len(stale(m.lint())) == 1


# 공유 vault의 로컬 경로 경고

HOME_WARN = "다른 컴퓨터에서 안 맞는 경로"


@pytest.mark.parametrize("path", ["~/src/api/docs/a.md", "/Users/someone/src/api", "/home/someone/api", "C:\\Users\\someone\\api"])
def test_shared_vault_note_with_a_home_path_warns(m, path):
    m.note("team", "concepts/x.md", f"---\ntitle: x\ntype: Concept\ndescription: 엑스\n---\n\n- 설정은 {path} 에 있다\n")
    [line] = [line for line in m.lint() if HOME_WARN in line]
    assert line.startswith("[경고] team/concepts/x.md") and path in line


def test_home_path_in_shared_frontmatter_warns(m):
    m.note("team", "sources/api--a.md", source("~/src/api", m.first))
    assert any(HOME_WARN in line and "~/src/api" in line for line in m.lint())


def test_home_path_inside_a_code_block_or_in_a_personal_vault_does_not_warn(m):
    body = "---\ntitle: x\ntype: Concept\ndescription: 엑스\n---\n\n- 설치 예시\n\n```sh\ncd ~/src/api\n```\n"
    m.note("team", "concepts/x.md", body)
    m.note("mine", "concepts/y.md", "---\ntitle: y\ntype: Concept\ndescription: 와이\n---\n\n- 설정은 ~/src/api 에 있다\n")
    assert not any(HOME_WARN in line for line in m.lint())
