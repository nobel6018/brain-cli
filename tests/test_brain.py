"""brain.py 동작 고정 테스트. CLI를 공개 인터페이스로 삼아 bare 원격과 클론 2개로 검증한다.

실행: uv run --with pytest --with pyyaml pytest -q tests
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

CLI = Path(__file__).resolve().parent.parent / "brain.py"
NOTE = "decisions/2026-11-29-cache.md"
CACHE_NOTE = """---
title: 캐시 전략
type: Decision
status: active
date: 2026-11-29
owner: owner
description: 세션은 Redis에 둔다
aliases:
- cache
---

## 결정
첫째 줄: Redis를 세션 저장에 쓴다.

둘째 줄: TTL은 1시간.

셋째 줄: 장애 시 DB로 바로 간다.
"""
REDIS_NOTE = """---
title: Redis
type: Concept
description: 인메모리 저장소
---

- 인메모리 저장소. [[cache]]
"""


def git(cwd, *args, check=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)


class Team:
    """bare 원격 하나와 동료 두 명(A=Alice, B=Bob)의 클론."""

    def __init__(self, root: Path):
        self.root = root
        self.origin = root / "origin.git"
        git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        seed = root / "seed"
        git(root, "clone", "-q", str(self.origin), str(seed))
        (seed / ".brain").mkdir()
        (seed / ".brain" / "config.json").write_text(json.dumps(
            {"name": "team", "title": "팀", "scope": "시험", "shared": True, "email_domain": "example.com",
             "members": {}, "teams": {"webhook": ""}}), encoding="utf-8")
        for rel, text in ((NOTE, CACHE_NOTE), ("concepts/redis.md", REDIS_NOTE)):
            (seed / rel).parent.mkdir(parents=True, exist_ok=True)
            (seed / rel).write_text(text, encoding="utf-8")
        git(seed, "add", "-A")
        git(seed, "-c", "user.email=seed@example.com", "-c", "user.name=Seed", "commit", "-qm", "seed")
        git(seed, "push", "-q", "origin", "main")
        for who, name in (("A", "Alice"), ("B", "Bob")):
            git(root, "clone", "-q", str(self.origin), str(root / who))
            git(root / who, "config", "user.email", f"{name.lower()}@example.com")
            git(root / who, "config", "user.name", name)
            self.registry(who, [("team", root / who)])

    def registry(self, who, vaults):
        (self.root / f"reg-{who}.json").write_text(json.dumps(
            {"vaults": [{"name": n, "path": str(p), "remote": "https://github.com/example/team-brain.git"} for n, p in vaults]}),
            encoding="utf-8")

    def brain(self, who, *args) -> subprocess.CompletedProcess:
        env = {**os.environ, "BRAIN_VAULTS": str(self.root / f"reg-{who}.json"),
               "BRAIN_NOTIFY_DRYRUN": str(self.root / f"notify-{who}.jsonl"),
               "XDG_CACHE_HOME": str(self.root / f"cache-{who}"), "BRAIN_PROJECTS": str(self.root / "projects")}
        return subprocess.run([sys.executable, str(CLI), *args], cwd=self.root / who, env=env,
                              capture_output=True, text=True, encoding="utf-8")

    def edit(self, who, rel, old, new):
        p = self.root / who / rel
        text = p.read_text(encoding="utf-8")
        assert old in text, f"{who}:{rel} has no {old!r}"
        p.write_text(text.replace(old, new), encoding="utf-8")

    def write(self, who, rel, text):
        p = self.root / who / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def remote(self, rel) -> str:
        return git(self.origin, "show", f"main:{rel}").stdout

    def remote_has(self, rel) -> bool:
        return git(self.origin, "cat-file", "-e", f"main:{rel}", check=False).returncode == 0

    def cards(self, who) -> list[dict]:
        p = self.root / f"notify-{who}.jsonl"
        if not p.exists():
            return []
        return [json.loads(line)["attachments"][0]["content"] for line in p.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def team(tmp_path):
    return Team(tmp_path)


def mentioned(card) -> set[str]:
    return {m["mentioned"]["id"] for m in card["msteams"]["entities"]}


def test_edits_on_different_lines_merge_without_conflict(team):
    team.edit("A", NOTE, "TTL은 1시간", "TTL은 30분")
    team.edit("B", NOTE, "장애 시 DB로 바로 간다", "장애 시 서킷 브레이커를 연다")
    assert team.brain("A", "sync", "push").stdout == ""
    assert team.brain("B", "sync", "push").stdout == ""
    text = team.remote(NOTE)
    assert "TTL은 30분" in text and "서킷 브레이커" in text and "[!conflict]" not in text
    assert team.cards("B") == []


def test_same_line_conflict_keeps_both_versions_pushes_and_mentions_three_people(team):
    team.edit("A", NOTE, "Redis를 세션 저장에 쓴다", "Redis는 쓰지 않고 DynamoDB로 간다")
    team.edit("B", NOTE, "Redis를 세션 저장에 쓴다", "Redis를 세션과 랭킹 저장에 쓴다")
    team.brain("A", "sync", "push")
    out = team.brain("B", "sync", "push").stdout
    assert "충돌" in out
    text = team.remote(NOTE)
    assert "DynamoDB로 간다" in text and "세션과 랭킹" in text and "> [!conflict] c-" in text
    assert "Alice" in text and "Bob" in text
    assert text.startswith("---\n") and "\n---\n\n## 결정" in text  # frontmatter와 빈 줄 유지
    [card] = team.cards("B")
    assert mentioned(card) == {"owner@example.com", "alice@example.com", "bob@example.com"}
    assert any(a.get("url", "").endswith(NOTE) for a in card.get("actions", []))
    # 동료 쪽: 다음 세션에서 받고, 미해결 충돌을 알리고, lint가 막는다
    assert "미해결 충돌" in team.brain("A", "sync", "pull").stdout
    assert team.brain("A", "lint").returncode == 1
    assert NOTE in team.brain("A", "conflicts").stdout
    assert "(충돌 미해결)" in (team.root / "A" / "INDEX.md").read_text(encoding="utf-8")


def test_alias_lists_are_unioned(team):
    team.edit("A", NOTE, "- cache\n", "- cache\n- 캐시\n")
    team.edit("B", NOTE, "- cache\n", "- cache\n- redis-cache\n")
    team.brain("A", "sync", "push")
    team.brain("B", "sync", "push")
    text = team.remote(NOTE)
    assert "- 캐시" in text and "- redis-cache" in text and "[!conflict]" not in text


def test_frontmatter_scalar_conflict_keeps_first_pushed_value_and_records_both(team):
    team.edit("A", NOTE, "status: active", "status: superseded")
    team.edit("B", NOTE, "status: active", "status: draft")
    team.brain("A", "sync", "push")
    team.brain("B", "sync", "push")
    text = team.remote(NOTE)
    assert "status: superseded" in text.split("\n---\n")[0]
    assert "[!conflict]" in text and "draft" in text


def test_new_notes_on_both_sides_only_regenerate_index(team):
    team.write("A", "concepts/ttl.md", "---\ntitle: TTL\ntype: Concept\ndescription: 만료 시간\n---\n\n- 만료 시간\n")
    team.write("B", "concepts/lru.md", "---\ntitle: LRU\ntype: Concept\ndescription: 축출 정책\n---\n\n- 축출 정책\n")
    team.brain("A", "sync", "push")
    assert team.brain("B", "sync", "push").stdout == ""
    index = team.remote("INDEX.md")
    assert "concepts/ttl.md" in index and "concepts/lru.md" in index and "[!conflict]" not in index


def test_delete_versus_edit_keeps_the_edit(team):
    git(team.root / "A", "rm", "-q", "concepts/redis.md")
    team.edit("B", "concepts/redis.md", "인메모리 저장소.", "인메모리 키값 저장소.")
    team.brain("A", "sync", "push")
    team.brain("B", "sync", "push")
    assert "인메모리 키값 저장소" in team.remote("concepts/redis.md")


def test_push_rejected_by_a_racing_push_is_retried(team):
    hook = team.root / "B" / ".git" / "hooks" / "pre-push"
    marker = team.root / "raced"
    hook.write_text(f"""#!/bin/sh
if [ ! -f "{marker}" ]; then
  touch "{marker}"
  cd "{team.root / 'A'}" && echo "- race" >> concepts/redis.md && git commit -qam race && git push -q origin main
fi
exit 0
""")
    hook.chmod(0o755)
    team.write("B", "concepts/lru.md", "---\ntitle: LRU\ntype: Concept\ndescription: 축출 정책\n---\n\n- 축출 정책\n")
    assert team.brain("B", "sync", "push").stdout == ""
    assert team.remote_has("concepts/lru.md") and "- race" in team.remote("concepts/redis.md")


def test_fresh_pulls_only_when_stale_and_clean(team):
    team.brain("B", "sync", "pull")
    team.edit("A", "concepts/redis.md", "인메모리 저장소.", "인메모리 저장소 (A).")
    team.brain("A", "sync", "push")
    b_note = team.root / "B" / "concepts" / "redis.md"
    team.brain("B", "sync", "fresh")
    assert "(A)" not in b_note.read_text(encoding="utf-8"), "5분 안에는 받지 않는다"
    stamp = team.root / "B" / ".git" / "brain-last-fetch"
    stamp.write_text("0", encoding="utf-8")
    team.write("B", "scratch.txt", "dirty")
    team.brain("B", "sync", "fresh")
    assert "(A)" not in b_note.read_text(encoding="utf-8"), "작업 트리가 더러우면 받지 않는다"
    (team.root / "B" / "scratch.txt").unlink()
    team.brain("B", "sync", "fresh")
    assert "(A)" in b_note.read_text(encoding="utf-8")


def test_push_without_changes_does_not_use_the_network(team):
    git(team.root / "B", "remote", "set-url", "origin", str(team.root / "missing.git"))
    assert team.brain("B", "sync", "push").stdout == ""
    team.write("B", "concepts/lru.md", "---\ntitle: LRU\ntype: Concept\ndescription: 축출\n---\n\n- 축출\n")
    assert "fetch 실패" in team.brain("B", "sync", "push").stdout


def test_team_vault_note_linking_another_vault_is_a_lint_error(team, tmp_path):
    personal = tmp_path / "P"
    git(tmp_path, "init", "-q", str(personal))
    (personal / "concepts").mkdir()
    (personal / "concepts" / "diary.md").write_text("---\ntitle: 일기\ntype: Concept\ndescription: 개인\n---\n\n- 개인\n", encoding="utf-8")
    team.registry("A", [("team", team.root / "A"), ("personal", personal)])
    team.write("A", "concepts/link.md", "---\ntitle: 링크\ntype: Concept\ndescription: 시험\n---\n\n- [[diary]]\n")
    r = team.brain("A", "lint")
    assert r.returncode == 1 and "다른 vault로 링크" in r.stdout


def test_index_hides_superseded_decisions(team):
    team.write("A", "decisions/2026-11-30-new.md", "---\ntitle: 새 결정\ntype: Decision\nstatus: active\ndate: 2026-11-30\ndescription: 새것\n---\n\n## 결정\n새것\n")
    team.edit("A", NOTE, "status: active", "status: superseded\nsuperseded_by: decisions/2026-11-30-new")
    team.brain("A", "index")
    index = (team.root / "A" / "INDEX.md").read_text(encoding="utf-8")
    assert "2026-11-30-new.md" in index and NOTE not in index


VENDOR = ["three.min.js", "marked.umd.js", "purify.min.js", "PretendardVariable.woff2"]
HOST_VENDOR = Path(os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "brain" / "vendor"


def test_visual_is_an_alias_of_visualize(team):
    r = team.brain("A", "visual", "--help")
    assert r.returncode == 0 and "--no-open" in r.stdout, r.stdout + r.stderr


def test_visualize_builds_one_offline_file_from_the_vendor_cache(team, monkeypatch):
    if not all((HOST_VENDOR / n).exists() for n in VENDOR):
        pytest.skip("vendor 캐시가 없음. brain visualize 를 한 번 돌려 받아 둔다")
    cache = team.root / "cache-A" / "brain" / "vendor"
    cache.mkdir(parents=True)
    for n in VENDOR + ["carina-eso1208a.jpg"]:  # 배경 사진은 없어도 된다(없으면 배경 없이 그린다)
        if (HOST_VENDOR / n).exists():
            shutil.copy(HOST_VENDOR / n, cache / n)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")  # 캐시를 두고 받으러 가면 실패한다
    out = team.root / "graph.html"
    r = team.brain("A", "visualize", "--no-open", "--no-voice", "--out", str(out))  # 음성은 모델(약 385MB)이 있어야 해서 뺀다
    assert r.returncode == 0, r.stdout + r.stderr
    html = out.read_text(encoding="utf-8")
    assert not any(slot in html for slot in ("/*FONT*/", "/*BG*/", "/*VENDOR*/", "/*DATA*/null"))
    assert "캐시 전략" in html and "concepts/redis.md" in html
    assert "WebGLRenderer" in html and "DOMPurify" in html and "base64,d09GMg" in html  # three.js, 글꼴(woff2)
    assert "<script src" not in html


def load_brain():
    import importlib.util
    spec = importlib.util.spec_from_file_location("brain_mod", CLI)
    b = importlib.util.module_from_spec(spec); sys.modules["brain_mod"] = b; spec.loader.exec_module(b)
    return b


def test_voice_reads_counts_the_way_people_say_them():
    b = load_brain()
    assert [b.ko_num(n) for n in (0, 10, 11, 111, 818, 1675, 10000, 12345)] == ["영", "십", "십일", "백십일", "팔백십팔", "천육백칠십오", "만", "만이천삼백사십오"]
    assert [b.ko_count(n) for n in (1, 3, 11, 20, 25, 99, 187)] == ["한", "세", "열한", "스무", "스물다섯", "아흔아홉", "백팔십칠"]


def test_signals_flag_only_what_the_screen_does_not_show():
    b = load_brain()
    node = lambda i, t, last, **kw: {"id": i, "title": i, "type": t, "last": last, **kw}
    nodes = [node("old", "Decision", 10), node("cited", "Concept", 40), node("hub", "Project", 100), node("log", "Journal", 10),
             node("fight", "Concept", 90, conflict=True), node("was", "Decision", 50), node("now", "Decision", 60)]
    links = [{"source": "old", "target": "cited"}, {"source": "old", "target": "hub"}, {"source": "log", "target": "cited"},
             {"source": "was", "target": "now", "kind": "supersede"}]
    links += [{"source": f"x{k}", "target": "hub"} for k in range(25)]  # 허브: 연결이 많아 늘 바뀐다
    nodes += [node(f"x{k}", "Concept", 100) for k in range(25)]
    g = {"nodes": nodes, "links": links, "today": 100}
    b.note_signals(g)
    by = {n["id"]: n for n in nodes}
    assert by["old"]["signal_ref"] == "cited" and "30일 뒤" in by["old"]["signal"], "허브가 아니라 가리킨 노트를 근거로 든다"
    assert by["log"]["signal"] == "", "일지는 지난 일의 기록이라 어긋나지 않는다"
    assert "충돌" in by["fight"]["signal"] and by["was"]["signal_ref"] == "now"
    lines = b.voice_lines(g, pending_count=3, hour=20)
    assert "삼십일 뒤" in lines["note:old"], "소리는 숫자를 한글 수로 읽는다"
    assert lines["boot"].startswith("좋은 저녁입니다.") and "후보 세 건" in lines["boot"] and "충돌 한 건" in lines["boot"]
    assert set(lines) == {"boot", "note:none"} | {"note:" + n["id"] for n in nodes if n["signal"]}, "신호가 없는 노트는 짧은 한 문장을 같이 쓴다"


def test_conflict_notice_waits_until_the_push_succeeds(team):
    team.edit("A", NOTE, "Redis를 세션 저장에 쓴다", "Redis는 쓰지 않고 DynamoDB로 간다")
    team.edit("B", NOTE, "Redis를 세션 저장에 쓴다", "Redis를 세션과 랭킹 저장에 쓴다")
    team.brain("A", "sync", "push")
    hook = team.origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho rejected >&2\nexit 1\n")
    hook.chmod(0o755)
    assert "push 실패" in team.brain("B", "sync", "push").stdout
    assert team.cards("B") == [], "동료가 받을 수 없는 충돌은 알리지 않는다"
    hook.unlink()
    team.brain("B", "sync", "push")
    assert "[!conflict]" in team.remote(NOTE)
    [card] = team.cards("B")
    assert mentioned(card) == {"owner@example.com", "alice@example.com", "bob@example.com"}


def test_two_syncs_at_once_in_one_clone_both_land(team):
    team.edit("A", "concepts/redis.md", "인메모리 저장소.", "인메모리 저장소 (A).")
    team.brain("A", "sync", "push")
    team.write("B", "concepts/ttl.md", "---\ntitle: TTL\ntype: Concept\ndescription: 만료 시간\n---\n\n- 만료 시간\n")
    team.write("B", "concepts/lru.md", "---\ntitle: LRU\ntype: Concept\ndescription: 축출 정책\n---\n\n- 축출 정책\n")
    results = [None, None]

    def sync(i):
        results[i] = team.brain("B", "sync", "push")
    threads = [threading.Thread(target=sync, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [(r.stdout, r.stderr) for r in results] == [("", ""), ("", "")]
    assert team.remote_has("concepts/ttl.md") and team.remote_has("concepts/lru.md")
    assert "(A)" in team.remote("concepts/redis.md")


def test_sync_finishes_a_rebase_left_by_a_killed_run(team):
    team.edit("A", NOTE, "Redis를 세션 저장에 쓴다", "Redis는 쓰지 않고 DynamoDB로 간다")
    team.brain("A", "sync", "push")
    b = team.root / "B"
    team.edit("B", NOTE, "Redis를 세션 저장에 쓴다", "Redis를 세션과 랭킹 저장에 쓴다")
    git(b, "commit", "-qam", "bob")
    git(b, "fetch", "-q")
    assert git(b, "rebase", "origin/main", check=False).returncode != 0, "충돌로 멈춘 rebase를 만든다"
    (b / ".git" / "brain-rebasing").write_text("99999", encoding="utf-8")  # brain이 rebase 도중 죽었을 때 남는 표시
    assert "충돌" in team.brain("B", "sync", "push").stdout
    assert git(b, "rev-parse", "HEAD").stdout == git(team.origin, "rev-parse", "main").stdout
    text = team.remote(NOTE)
    assert "DynamoDB로 간다" in text and "세션과 랭킹" in text


def test_sync_leaves_a_rebase_the_user_started_alone(team):
    team.edit("A", NOTE, "Redis를 세션 저장에 쓴다", "Redis는 쓰지 않고 DynamoDB로 간다")
    team.brain("A", "sync", "push")
    b = team.root / "B"
    team.edit("B", NOTE, "Redis를 세션 저장에 쓴다", "Redis를 세션과 랭킹 저장에 쓴다")
    git(b, "commit", "-qam", "bob")
    git(b, "fetch", "-q")
    git(b, "rebase", "origin/main", check=False)
    out = team.brain("B", "sync", "push").stdout
    assert "직접 진행 중인 rebase" in out
    assert (b / ".git" / "rebase-merge").exists() or (b / ".git" / "rebase-apply").exists()
    assert "세션과 랭킹" not in team.remote(NOTE)


def _lint_lines(team, slug) -> list[str]:
    return [line for line in team.brain("A", "lint").stdout.splitlines() if slug in line]


def test_lint_warns_when_first_body_line_repeats_description(team):
    team.write("A", "concepts/e5.md", "---\ntitle: e5\ntype: Concept\ndescription: 다국어 임베딩 모델(1024차원)\n---\n\n- 다국어 임베딩 모델, 1024차원\n")
    assert any("본문 첫 줄이 description을 되풀이함" in line for line in _lint_lines(team, "e5"))


def test_lint_is_quiet_when_first_body_line_adds_new_content(team):
    team.write("A", "concepts/e5.md", "---\ntitle: e5\ntype: Concept\ndescription: 다국어 임베딩 모델(1024차원)\n---\n\n- 질의에 query: 접두어를 붙인다\n")
    assert not any("되풀이" in line for line in _lint_lines(team, "e5"))


def test_lint_checks_the_line_under_a_heading_in_a_decision(team):
    team.write("A", "decisions/2026-11-30-e5.md", "---\ntitle: e5 채택\ntype: Decision\nstatus: active\ndate: 2026-11-30\ndescription: 다국어 임베딩 모델(1024차원)을 쓴다\n---\n\n## 결정\n다국어 임베딩 모델(1024차원)을 쓴다.\n")
    assert any("본문 첫 줄이 description을 되풀이함" in line for line in _lint_lines(team, "2026-11-30-e5"))


def set_topics(team, who, topics, **extra):
    p = team.root / who / ".brain" / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8"))
    cfg["index"] = {"topics": topics, **extra}
    p.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")


def test_two_level_index_puts_topic_lists_under_brain_dir(team):
    set_topics(team, "A", [{"name": "cache", "desc": "캐시", "match": "cache|캐시"}])
    team.write("A", "concepts/deploy.md", "---\ntitle: 배포\ntype: Concept\ndescription: 배포 순서\n---\n\n- 순서\n")
    team.write("A", "concepts/pinned.md", "---\ntitle: 고정\ntype: Concept\ndescription: 주제 지정\ntopic: cache\n---\n\n- 지정\n")
    team.brain("A", "index")
    vault = team.root / "A"
    top = (vault / "INDEX.md").read_text(encoding="utf-8")
    cache = (vault / ".brain/index/cache.md").read_text(encoding="utf-8")
    other = (vault / ".brain/index/other.md").read_text(encoding="utf-8")
    assert "| cache | 2 | 캐시 | .brain/index/cache.md |" in top and NOTE not in top
    assert NOTE in cache and "concepts/pinned.md" in cache and "concepts/deploy.md" in other
    assert team.brain("A", "lint").returncode == 0


def test_big_topic_is_split_by_type_and_stale_lists_are_removed(team):
    set_topics(team, "A", [{"name": "cache", "match": "cache|redis"}], split_by_type_tokens=1)
    team.brain("A", "index")
    vault = team.root / "A"
    top = (vault / "INDEX.md").read_text(encoding="utf-8")
    assert "decisions .brain/index/cache-decisions.md" in top and (vault / ".brain/index/cache-concepts.md").exists()
    set_topics(team, "A", [])
    team.brain("A", "index")
    assert not list((vault / ".brain/index").glob("*.md")) and NOTE in (vault / "INDEX.md").read_text(encoding="utf-8")


def test_lint_warns_unknown_topic(team):
    set_topics(team, "A", [{"name": "cache", "match": "cache|redis"}])
    team.write("A", "concepts/x.md", "---\ntitle: 엑스\ntype: Concept\ndescription: 시험\ntopic: nope\n---\n\n- 시험\n")
    r = team.brain("A", "lint")
    assert "topic nope" in r.stdout and "주제 없는 노트" in r.stdout
