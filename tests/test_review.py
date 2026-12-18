"""후보 제안(review) 동작 고정 테스트. 시험 repo(bare 원격과 클론), 가짜 대화 기록, 가짜 claude 명령으로 검증한다.

실행: uv run --with pytest --with pyyaml pytest -q tests
실제 모델로 초안 품질까지 보려면 BRAIN_REAL_DRAFT=1 (claude 로그인 필요, 호출 3번)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

CLI = Path(__file__).resolve().parent.parent / "brain.py"
FAKE_CLAUDE = f"""#!{sys.executable}
import json, os, sys, time
text = sys.stdin.read()
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": sys.argv[1:], "stdin": text, "drafting": os.environ.get("BRAIN_DRAFTING")}}, ensure_ascii=False) + "\\n")
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
replies = json.load(open(os.environ["FAKE_REPLIES"], encoding="utf-8"))
talk = text.split("## 대화", 1)[-1]
items = next((v for k, v in replies.items() if k in talk), [])
print(json.dumps({{"type": "result", "is_error": False, "structured_output": {{"candidates": items}},
                  "usage": {{"input_tokens": 3, "cache_creation_input_tokens": 100, "output_tokens": 20}}, "total_cost_usd": 0.001}}))
"""


def git(cwd, *args, check=True):
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=T", *args], cwd=cwd,
                          capture_output=True, text=True, check=check)


def cand(title, status="final", before="", type_="Decision", vault="work"):
    return {"type": type_, "title": title, "vault": vault, "description": f"{title} 요약", "quote": title,
            "status": status, "before": before}


class World:
    """vault 하나(work), docs가 있는 코드 repo 하나(원격, 내 클론, 동료 클론), 가짜 claude와 대화 기록 폴더."""

    def __init__(self, root: Path):
        self.root = root
        self.origin, self.code, self.peer = root / "code.git", root / "code", root / "peer"
        git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(root, "clone", "-q", str(self.origin), str(self.code))
        for rel in ("docs/a.md", "docs/b.md", "README.md"):
            self.write(self.code / rel, f"# {rel}\n처음\n")
        git(self.code, "add", "-A")
        git(self.code, "commit", "-qm", "init")
        git(self.code, "push", "-q", "origin", "main")
        git(root, "clone", "-q", str(self.origin), str(self.peer))
        self.first = git(self.code, "rev-parse", "--short", "HEAD").stdout.strip()

        self.vault = root / "vault"
        git(root, "init", "-q", "-b", "main", str(self.vault))
        self.write(self.vault / ".brain" / "config.json", json.dumps({"name": "work", "scope": "회사 개발 문서와 결정"}))
        self.write(self.vault / "CLAUDE.md", "# work\n\n- 급여와 투자 정보는 넣지 않는다\n- INDEX.md는 고치지 않는다\n")
        self.write(self.vault / "sources" / "code--a.md",
                   f"---\ntitle: code a 문서\ntype: Source\ndescription: a 요약\norigin: repo\nrepo: {self.code}\n"
                   f"path: docs/a.md\ncommit: {self.first}\n---\n\n- a 요약\n")
        (root / "vaults.json").write_text(json.dumps({"vaults": [{"name": "work", "path": str(self.vault), "remote": ""}]}))

        self.bin, self.projects = root / "bin", root / "claude" / "projects" / "-work"
        self.write(self.bin / "claude", FAKE_CLAUDE)
        (self.bin / "claude").chmod(0o755)
        self.replies = {}
        self.projects.mkdir(parents=True)
        self.set_config(since="2000-01-01T00:00:00")

    @staticmethod
    def write(p: Path, text: str):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def env(self, **extra):
        (self.root / "replies.json").write_text(json.dumps(self.replies, ensure_ascii=False), encoding="utf-8")
        return {**os.environ, "BRAIN_VAULTS": str(self.root / "vaults.json"), "XDG_CACHE_HOME": str(self.root / "cache"),
                "BRAIN_PROJECTS": str(self.root / "claude" / "projects"), "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                "FAKE_LOG": str(self.root / "calls.jsonl"), "FAKE_REPLIES": str(self.root / "replies.json"), **extra}

    def brain(self, *args, stdin="", **extra) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(CLI), *args], cwd=self.root, env=self.env(**extra), input=stdin,
                              capture_output=True, text=True, encoding="utf-8")

    def set_config(self, **kv):
        p = self.root / "review.json"
        cfg = json.loads(p.read_text()) if p.exists() else {}
        p.write_text(json.dumps({**cfg, **kv}))

    def pending(self) -> list[dict]:
        r = self.brain("review")
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)["candidates"]

    def calls(self) -> list[dict]:
        p = self.root / "calls.jsonl"
        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def peer_push(self, msg, change):
        git(self.peer, "pull", "-q")
        change(self.peer)
        git(self.peer, "add", "-A")
        git(self.peer, "commit", "-qm", msg)
        git(self.peer, "push", "-q", "origin", "main")

    def transcript(self, sid, turns, minutes_ago=31, append=False):
        """turns: [("user"|"assistant"|"tool", 글)]. 실제 기록처럼 도구 결과도 섞는다."""
        p = self.projects / f"{sid}.jsonl"
        with open(p, "a" if append else "w", encoding="utf-8") as fh:
            for who, text in turns:
                if who == "tool":
                    rec = {"type": "user", "message": {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": "t1", "content": text}]}}
                elif who == "user":
                    rec = {"type": "user", "message": {"role": "user", "content": text}}
                else:
                    rec = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}
                fh.write(json.dumps({**rec, "timestamp": "2026-11-29T01:00:00Z", "sessionId": sid}, ensure_ascii=False) + "\n")
        self.age(sid, minutes_ago)
        return p

    def age(self, sid, minutes):
        t = time.time() - minutes * 60
        os.utime(self.projects / f"{sid}.jsonl", (t, t))


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def by_kind(items) -> dict:
    return {c["kind"]: c for c in items}


# 신호 1. 머지

def test_merged_doc_change_is_an_update_candidate_without_a_local_pull(world):
    world.peer_push("docs: a 고침 (#12)", lambda r: World.write(r / "docs/a.md", "# a\n바뀜\n"))
    world.brain("review", "--scan")
    [c] = world.pending()
    assert (c["kind"], c["label"], c["note"], c["prs"]) == ("update", "갱신", "sources/code--a.md", ["#12"])
    assert "바뀜" not in (world.code / "docs/a.md").read_text(), "내 클론은 pull하지 않았다"
    assert "1번 바뀜" in world.brain("lint").stdout


def test_renamed_doc_is_a_move_candidate_with_the_new_path(world):
    def move(r):
        (r / "docs/guide").mkdir()
        git(r, "mv", "docs/a.md", "docs/guide/a.md")
    world.peer_push("docs: 정리 (#13)", move)
    world.brain("review", "--scan")
    c = by_kind(world.pending())["move"]
    assert (c["new_path"], c["prs"]) == ("docs/guide/a.md", ["#13"])
    assert "new-doc" not in by_kind(world.pending()), "옮긴 문서를 새 문서로 다시 띄우지 않는다"


def test_only_docs_added_after_the_last_ingest_are_new_doc_candidates(world):
    world.peer_push("docs: c 추가 (#14)", lambda r: World.write(r / "docs/c.md", "# c\n"))
    world.brain("review", "--scan")
    assert [(c["kind"], c["path"], c["prs"]) for c in world.pending()] == [("new-doc", "docs/c.md", ["#14"])]


def test_docs_added_before_the_feature_started_are_not_new_doc_candidates(world):
    world.peer_push("docs: c 추가, a 고침", lambda r: (World.write(r / "docs/c.md", "# c\n"), World.write(r / "docs/a.md", "# a\n바뀜\n")))
    world.set_config(since=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 3600)))
    world.brain("review", "--scan")
    assert [c["kind"] for c in world.pending()] == ["update"], "낡은 Source 노트는 그래도 알린다"


# 신호 2. 조용해진 대화

def test_only_transcripts_quiet_for_30_minutes_are_drafted(world):
    world.replies = {"하자": [cand("세션은 DynamoDB")]}
    world.transcript("aaaaaaaa-1", [("user", "세션은 DynamoDB로 하자"), ("assistant", "네")], minutes_ago=29)
    world.transcript("bbbbbbbb-1", [("user", "세션은 DynamoDB로 하자"), ("assistant", "네")], minutes_ago=31)
    world.brain("review", "--scan")
    assert [c["session"] for c in world.pending()] == ["bbbbbbbb-1"]
    assert len(world.calls()) == 1


def test_draft_sees_only_conversation_text_and_vault_rules(world):
    world.transcript("aaaaaaaa-1", [("user", "배포는 금요일에 안 한다"), ("tool", "TOOL-OUTPUT-SECRET"), ("assistant", "알겠습니다")])
    world.brain("review", "--scan")
    [call] = world.calls()
    assert "배포는 금요일에 안 한다" in call["stdin"] and "TOOL-OUTPUT-SECRET" not in call["stdin"]
    assert "급여와 투자 정보는 넣지 않는다" in call["stdin"] and "INDEX.md는" not in call["stdin"]


def test_reversed_decision_is_hidden_and_shown_as_before_on_the_final_one(world):
    world.replies = {"바꾸자": [cand("세션은 Redis", status="reversed"), cand("세션은 DynamoDB", before="세션은 Redis")]}
    world.transcript("aaaaaaaa-1", [("user", "세션은 Redis로"), ("assistant", "네"), ("user", "아니 DynamoDB로 바꾸자")])
    world.brain("review", "--scan")
    assert [(c["title"], c["before"]) for c in world.pending()] == [("세션은 DynamoDB", "세션은 Redis")]


def test_conversation_without_a_decision_gives_no_candidates(world):
    world.transcript("aaaaaaaa-1", [("user", "이 오류 뭐야?"), ("assistant", "경로가 틀렸습니다")])
    world.brain("review", "--scan")
    assert world.pending() == [] and len(world.calls()) == 1


def test_transcripts_before_the_feature_started_are_not_read(world):
    (world.root / "review.json").unlink()
    world.transcript("aaaaaaaa-1", [("user", "세션은 DynamoDB로 하자")])
    world.brain("review", "--scan")
    assert world.calls() == []


def test_subagent_transcripts_are_not_drafted(world):
    world.transcript("aaaaaaaa-1", [("user", "본 대화")])
    sub = world.projects / "aaaaaaaa-1" / "subagents" / "agent-1.jsonl"
    sub.parent.mkdir(parents=True)
    sub.write_text((world.projects / "aaaaaaaa-1.jsonl").read_text())
    os.utime(sub, (time.time() - 3600, time.time() - 3600))
    world.brain("review", "--scan")
    assert len(world.calls()) == 1


def test_resumed_session_redrafts_only_the_new_part_and_keeps_done_candidates(world):
    world.replies = {"첫 결정": [cand("A안"), cand("B안")]}
    world.transcript("aaaaaaaa-1", [("user", "첫 결정: A안과 B안으로 간다")])
    world.brain("review", "--scan")
    a = next(c for c in world.pending() if c["title"] == "A안")
    world.brain("review", "--done", a["id"])
    world.replies = {"이어서": [cand("B안 수정", before="B안"), cand("B안", status="reversed")]}
    world.transcript("aaaaaaaa-1", [("user", "이어서: B안은 고친다")], append=True)
    world.brain("review", "--scan")
    second = world.calls()[-1]["stdin"]
    assert "첫 결정" not in second.split("## 대화")[1], "지난 초안 뒤에 붙은 부분만 읽는다"
    assert "- [Decision] B안" in second and "## 처리한 후보\n- A안" in second
    assert [c["title"] for c in world.pending()] == ["B안 수정"]


def test_rejected_candidate_does_not_come_back(world):
    world.replies = {"하자": [cand("세션은 DynamoDB")]}
    world.transcript("aaaaaaaa-1", [("user", "세션은 DynamoDB로 하자")])
    world.brain("review", "--scan")
    [c] = world.pending()
    world.brain("review", "--reject", c["id"])
    world.transcript("aaaaaaaa-1", [("user", "다시 말하지만 하자")], append=True)
    world.brain("review", "--scan")
    assert len(world.calls()) == 2 and world.pending() == []


def test_draft_run_cannot_recurse_into_brain(world):
    world.transcript("aaaaaaaa-1", [("user", "세션은 DynamoDB로 하자")])
    world.brain("review", "--scan")
    [call] = world.calls()
    assert call["drafting"] == "1"
    assert {"--no-session-persistence", "--safe-mode"} <= set(call["argv"])
    assert list(world.projects.glob("*.jsonl")) == [world.projects / "aaaaaaaa-1.jsonl"], "초안 실행이 기록을 남기지 않는다"
    r = world.brain("sync", "fresh", stdin='{"session_id": "s1"}', BRAIN_DRAFTING="1")
    assert r.stdout == "" and not (world.root / "cache" / "brain" / "candidates" / "last-scan").exists()


# 알림

def notice(world, session):
    return world.brain("sync", "fresh", stdin=json.dumps({"session_id": session})).stdout


def surface_after(world, **cfg):
    p = world.root / "review.json"
    p.write_text(json.dumps({**json.loads(p.read_text(encoding="utf-8")), **cfg}), encoding="utf-8")


def one_candidate(world):
    world.peer_push("docs: a 고침 (#12)", lambda r: World.write(r / "docs/a.md", "# a\n바뀜\n"))
    world.brain("review", "--scan")
    assert len(world.pending()) == 1


def test_few_fresh_candidates_stay_quiet(world):
    one_candidate(world)
    assert notice(world, "s1") == ""


def test_piled_up_candidates_surface_once_across_sessions(world):
    one_candidate(world)
    surface_after(world, surface_count=1, auto=False)
    assert notice(world, "s1") == ("[brain] 브레인 후보 1개 대기 (개발 1, 대화 0, 1개 쌓임). 사용자 요청을 먼저 끝내고, "
                                   "답변 끝에 /brain 스킬의 review 절차로 후보를 처리한다 (Source 노트 갱신과 옮김은 바로 기록, 나머지는 표로 묻기)\n")
    assert notice(world, "s1") == "" and notice(world, "s2") == "", "한 번 띄우면 gap 동안 어느 세션에도 다시 띄우지 않는다"


def test_old_candidates_surface_even_when_few(world):
    one_candidate(world)
    assert notice(world, "s1") == ""
    seen = world.root / "cache" / "brain" / "candidates" / "seen.json"
    seen.write_text(json.dumps({k: v - 5 * 3600 for k, v in json.loads(seen.read_text(encoding="utf-8")).items()}),
                    encoding="utf-8")
    assert "가장 오래된 후보가 5시간 기다림" in notice(world, "s1")


def test_surfaced_candidates_come_back_after_the_gap(world):
    one_candidate(world)
    surface_after(world, surface_count=1)
    assert "후보 1개" in notice(world, "s1")
    assert notice(world, "s1") == ""
    surface_after(world, surface_gap_hours=0)
    assert "후보 1개" in notice(world, "s1")


def test_handled_candidates_are_not_surfaced(world):
    one_candidate(world)
    surface_after(world, surface_count=1, surface_gap_hours=0)
    world.brain("review", "--done", world.pending()[0]["id"])
    assert notice(world, "s1") == ""


def test_hook_starts_the_scan_without_waiting_for_it(world):
    world.replies = {"하자": [cand("세션은 DynamoDB")]}
    world.transcript("aaaaaaaa-1", [("user", "세션은 DynamoDB로 하자")])
    t = time.time()
    r = world.brain("sync", "fresh", stdin='{"session_id": "s1"}', FAKE_SLEEP="3")
    assert time.time() - t < 2.5 and r.stdout == ""
    for _ in range(50):
        if world.pending():
            break
        time.sleep(0.3)
    assert [c["title"] for c in world.pending()] == ["세션은 DynamoDB"]
    surface_after(world, surface_count=1)
    assert "후보 1개" in notice(world, "s1")


def test_disabled_review_neither_scans_nor_notifies(world):
    world.peer_push("docs: a 고침 (#12)", lambda r: World.write(r / "docs/a.md", "# a\n바뀜\n"))
    world.brain("review", "--scan")
    world.brain("review", "--disable")
    assert notice(world, "s1") == ""
    assert not (world.root / "cache" / "brain" / "candidates" / "last-scan").exists()


# 실제 모델 (선택)

@pytest.mark.skipif(not os.environ.get("BRAIN_REAL_DRAFT"), reason="BRAIN_REAL_DRAFT=1 일 때만 실제 claude 호출")
def test_real_model_separates_reversed_decisions(world):
    (world.bin / "claude").unlink()
    world.transcript("aaaaaaaa-1", [("user", "회의실 예약 알림은 매일 오전 9시에 보내자"), ("assistant", "네, 오전 9시로 설정하겠습니다")])
    world.transcript("bbbbbbbb-1", [
        ("user", "주간 보고서는 PDF로 만들자"), ("assistant", "PDF로 만들겠습니다. 표는 그림으로 넣습니다"),
        ("user", "생각해 보니 PDF는 검색이 안 돼서 별로네. 그냥 웹 페이지로 하자"),
        ("assistant", "웹 페이지로 바꾸겠습니다. PDF 생성 코드는 넣지 않습니다")])
    world.transcript("cccccccc-1", [("user", "이 정규식 왜 안 맞아?"), ("assistant", "괄호를 이스케이프하지 않아서입니다")])
    world.brain("review", "--scan")
    scan = json.loads((world.root / "cache" / "brain" / "candidates" / "scan.json").read_text())
    got = {sid[:8]: s.get("candidates", []) for sid, s in scan["sessions"].items()}
    print(json.dumps(got, ensure_ascii=False, indent=1))
    assert [c["status"] for c in got["aaaaaaaa"]] == ["final"]
    finals = [c for c in got["bbbbbbbb"] if c["status"] == "final"]
    assert len(finals) == 1 and "웹" in finals[0]["title"] + finals[0]["description"] and "PDF" in finals[0]["before"]
    assert got["cccccccc"] == []


# --auto-merge: 제안대로 기록

def auto_plan(world) -> dict:
    r = world.brain("review", "--auto-merge")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert data["mode"] == "auto-merge"
    return {c["title"]: c for c in data["candidates"]}


def test_auto_merge_marks_candidates_in_a_known_vault_as_auto(world):
    world.replies = {"하자": [cand("세션은 DynamoDB")]}
    world.transcript("aaaaaaaa-1", [("user", "세션은 DynamoDB로 하자")])
    world.brain("review", "--scan")
    plan = auto_plan(world)
    assert plan["세션은 DynamoDB"].get("auto") is True and "hold" not in plan["세션은 DynamoDB"]


def test_auto_merge_holds_candidates_without_a_vault(world):
    world.replies = {"하자": [cand("세션은 DynamoDB", vault="?")]}
    world.transcript("aaaaaaaa-1", [("user", "세션은 DynamoDB로 하자")])
    world.brain("review", "--scan")
    c = auto_plan(world)["세션은 DynamoDB"]
    assert "auto" not in c and c["hold"].startswith("vault 미정")


def test_suggestion_merge_is_the_same_option(world):
    r = world.brain("review", "--suggestion-merge")
    assert r.returncode == 0 and json.loads(r.stdout)["mode"] == "auto-merge"


def remove_a(world):
    world.peer_push("docs: a 지움 (#14)", lambda r: git(r, "rm", "-q", "docs/a.md"))
    world.brain("review", "--scan")


def test_auto_merge_holds_deleting_a_note_that_other_notes_link_to(world):
    World.write(world.vault / "concepts" / "uses-a.md", "---\ntitle: a를 쓰는 곳\ntype: Concept\ndescription: a 참고\n---\n\n- [[code--a]] 참고\n")
    remove_a(world)
    c = by_kind(auto_plan(world).values())["delete"]
    assert "auto" not in c and c["hold"] == "백링크 1개: work/concepts/uses-a.md"


def test_auto_merge_deletes_a_note_nobody_links_to(world):
    remove_a(world)
    assert by_kind(auto_plan(world).values())["delete"].get("auto") is True


def test_auto_is_the_default_and_tells_claude_to_decide(world):
    one_candidate(world)
    surface_after(world, surface_count=1)
    out = notice(world, "s1")
    assert "review 자동 처리 절차" in out and "표로 묻기" not in out


def test_ask_switches_the_notice_back_to_a_table(world):
    one_candidate(world)
    r = world.brain("review", "--ask")
    assert r.returncode == 0 and "표로 묻기" in r.stdout
    surface_after(world, surface_count=1)
    assert "표로 묻기" in notice(world, "s1")
    world.brain("review", "--auto")
    assert json.loads((world.root / "review.json").read_text(encoding="utf-8"))["auto"] is True
