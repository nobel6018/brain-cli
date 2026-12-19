#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6"]
# ///
"""brain: 여러 vault(개인, 회사, 가족 등)를 하나로 다루는 마크다운 지식 저장소 CLI.

vault 하나는 git 저장소 하나다. 이 컴퓨터에 어떤 vault가 있는지는 ~/.config/brain/vaults.json 에,
vault 자체 설정(담는 범위, 팀 여부, Teams 웹훅, 구성원)은 각 vault의 .brain/config.json 에 둔다.

검색 엔진은 두지 않는다. Claude가 INDEX.md를 먼저 읽고 grep으로 찾는다.
2026-11-24 실측: 노트 58개, 질의 10개에서 grep 10/10, 벡터 검색(e5-large) 6/8.

명령: setup, vault, sync, index, search(초성), lint, conflicts, visualize, review, repo, update. 사용법은 README.md 참고.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import yaml

HOME = Path.home()
TOOL_DIR = Path(__file__).resolve().parent
SELF_REPO = Path(os.environ.get("BRAIN_SELF_REPO") or TOOL_DIR)  # 자동 갱신 대상. 테스트는 진짜 도구 저장소를 건드리지 않게 바꾼다
REGISTRY = Path(os.environ.get("BRAIN_VAULTS") or HOME / ".config" / "brain" / "vaults.json")
TYPES = ["Project", "Decision", "Concept", "Person", "Org", "Source", "Journal"]
FOLDERS = {"Project": "projects", "Decision": "decisions", "Concept": "concepts", "Person": "people",
           "Org": "orgs", "Source": "sources", "Journal": "journal"}
NOT_NOTES = {"README.md", "CLAUDE.md", "INDEX.md"}
SKIP_DIRS = {".git", ".brain", "node_modules"}
HOOK_MARK = "brain.py\" sync"
CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
FRESH_SECONDS = 300  # 프롬프트마다 도는 훅은 5분에 한 번만 네트워크를 쓴다
JOURNAL_IN_INDEX = 10
INDEX_TOKEN_LIMIT = 8000  # 넘으면 2단 목차로 나눌 때
INDEX_DIR = ".brain/index"  # 2단 목차의 하위 목차
OTHER_TOPIC = "기타"
TYPE_SPLIT_TOKENS = 4000  # 주제 하위 목차가 이보다 크면 type 별로 나눈다
OTHER_SHARE_LIMIT = 0.1  # 기타로 빠지는 노트가 이 비율을 넘으면 경고
BODY_CHAR_LIMIT = 1500  # 약 1k 토큰
DESC_CHAR_LIMIT = 80
DESC_OVERLAP_LIMIT = 0.5  # 실제 노트 10개에서 중복은 0.51 이상, 중복 아님은 0.27 이하였다
CONFLICT_RE = re.compile(r"^> \[!conflict\] (c-[0-9a-z-]+)", re.M)


# ---------- 공통 ----------

def run(cmd, cwd=None, timeout=30, env=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env={**os.environ, **(env or {})})


def git(repo: Path, *args, timeout=30):
    # 충돌 처리 중 rebase --continue가 편집기를 띄우지 않게
    return run(["git", *args], cwd=repo, timeout=timeout, env={"GIT_EDITOR": "true", "GIT_TERMINAL_PROMPT": "0"})


def first_line(s: str) -> str:
    lines = (s or "").strip().splitlines()
    return lines[0] if lines else "알 수 없는 오류"


def expand(p: str) -> Path:
    return Path(os.path.expanduser(str(p)))


def short_home(p: Path) -> str:
    try:
        return "~/" + p.resolve().relative_to(HOME.resolve()).as_posix()
    except ValueError:
        return str(p)


# ---------- vault ----------

@dataclass
class Vault:
    name: str
    path: Path
    remote: str = ""
    cfg: dict = field(default_factory=dict)

    @property
    def shared(self) -> bool:
        return bool(self.cfg.get("shared"))


def read_registry() -> list[dict]:
    if not REGISTRY.exists():
        return []
    return json.loads(REGISTRY.read_text(encoding="utf-8")).get("vaults", [])


def write_registry(items: list[dict]) -> None:
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY.write_text(json.dumps({"vaults": items}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def vault_cfg(path: Path) -> dict:
    p = path / ".brain" / "config.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def vaults(only: str | None = None) -> list[Vault]:
    out = []
    for it in read_registry():
        path = expand(it["path"])
        if (path / ".git").exists() and (only is None or it["name"] == only):
            out.append(Vault(it["name"], path, it.get("remote", ""), vault_cfg(path)))
    return out


def vault_template(name: str) -> dict:
    return {"name": name, "title": name, "scope": "이 vault에 담을 것을 한 줄로", "shared": False,
            "email_domain": "", "members": {}, "teams": {"webhook": ""}}


def register(name: str, path: Path, remote: str, log) -> None:
    items = [it for it in read_registry() if it["name"] != name]
    items.append({"name": name, "path": short_home(path), "remote": remote})
    write_registry(items)
    log(f"vault {name}: {short_home(path)} 등록")


def cmd_vault(args) -> int:
    log = print
    if args.action == "list":
        regs = read_registry()
        if not regs:
            print(f"등록된 vault 없음. brain vault add <이름> <원격 주소> [경로]  (목록 파일 {REGISTRY})")
        for it in regs:
            path = expand(it["path"])
            cfg = vault_cfg(path) if path.exists() else {}
            state = "" if (path / ".git").exists() else " (clone 안 됨)"
            shared = " [공유]" if cfg.get("shared") else ""
            print(f"{it['name']}{shared}\t{it['path']}{state}\t{cfg.get('scope', '')}")
        return 0
    path = expand(args.path) if args.path else HOME / "brain" / args.name
    if not (path / ".git").exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        r = run(["git", "clone", args.remote, str(path)], timeout=300)
        if r.returncode != 0:
            print(f"clone 실패: {first_line(r.stderr)}")
            return 1
        log(f"clone 완료: {path}")
    cfgp = path / ".brain" / "config.json"
    if not cfgp.exists():
        cfgp.parent.mkdir(parents=True, exist_ok=True)
        cfgp.write_text(json.dumps(vault_template(args.name), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        log(f"{cfgp} 를 만들었습니다. scope(담을 것)를 채우세요")
    register(args.name, path, args.remote, log)
    return 0


# ---------- 노트 읽기 ----------

FM_RE = re.compile(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.S)
H1_RE = re.compile(r"^#\s+(.+)$", re.M)
FENCE_RE = re.compile(r"^(\x60{3,}|~{3,}).*?^\1\s*$", re.S | re.M)
INLINE_CODE_RE = re.compile(r"\x60[^\x60\n]*\x60")
LINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
BULLET_RE = re.compile(r"^\s*[-*]\s+(?:\[[^\]]*\]\s*)?(.+)$", re.M)


@dataclass
class Note:
    repo: str
    path: Path
    rel: str
    fm: dict
    body: str
    title: str
    fm_error: str | None = None
    links: list = field(default_factory=list)
    fm_text: str = ""

    @property
    def id(self) -> str:
        return f"{self.repo}/{self.rel}"

    @property
    def type(self):
        return self.fm.get("type")

    @property
    def conflicts(self) -> list[str]:
        return CONFLICT_RE.findall(self.body)

    @property
    def description(self) -> str:
        d = self.fm.get("description")
        if not d:
            m = BULLET_RE.search(self.body.replace("\x60", ""))
            d = m.group(1) if m else ""
        d = LINK_RE.sub(lambda m: m.group(1).split("|")[-1], str(d).replace("\x60", "")).strip()
        return d if len(d) <= 90 else d[:89] + "…"


def norm(s: str) -> str:
    return unicodedata.normalize("NFC", str(s)).strip().lower()


def split_fm(text: str):
    """(frontmatter 원문 또는 None, dict, 본문, 오류)"""
    m = FM_RE.match(text)
    if not m:
        return None, {}, text, None
    try:
        fm = yaml.safe_load(m.group(1)) or {}
        if not isinstance(fm, dict):
            return m.group(1), {}, text[m.end():], "frontmatter가 key: value 형태가 아님"
        return m.group(1), fm, text[m.end():], None
    except yaml.YAMLError as e:
        return m.group(1), {}, text[m.end():], first_line(str(e))


def load_notes(vs: list[Vault] | None = None) -> list[Note]:
    notes = []
    for v in (vs if vs is not None else vaults()):
        for p in sorted(v.path.rglob("*.md")):
            parts = p.relative_to(v.path).parts
            if any(part in SKIP_DIRS for part in parts):
                continue
            rel = "/".join(parts)
            if rel in NOT_NOTES:
                continue
            raw, fm, body, err = split_fm(p.read_text(encoding="utf-8"))
            h1 = H1_RE.search(body)
            title = str(fm.get("title") or (h1.group(1).strip() if h1 else p.stem))
            n = Note(v.name, p, rel, fm, body, title, err, fm_text=raw or "")
            clean = INLINE_CODE_RE.sub("", FENCE_RE.sub("", body))
            n.links = [norm(t.split("|")[0].split("#")[0]) for t in LINK_RE.findall(clean)]
            notes.append(n)
    return notes


class Links:
    """Obsidian과 같은 규칙(파일 이름, 폴더/파일 경로, 제목, aliases). 같은 vault를 먼저 찾는다."""

    def __init__(self, notes):
        self.by_vault, self.all = {}, {}
        for n in notes:
            for k in [n.path.stem, n.rel[:-3], n.title, *(n.fm.get("aliases") or [])]:
                self.by_vault.setdefault(n.repo, {}).setdefault(norm(k), n)
                self.all.setdefault(norm(k), n)

    def resolve(self, key: str, from_vault: str) -> Note | None:
        key = norm(str(key).strip("[]"))
        return self.by_vault.get(from_vault, {}).get(key) or self.all.get(key)


# ---------- INDEX.md ----------

def index_lines(notes) -> list[str]:
    lines = []
    for t in TYPES:
        group = [n for n in notes if n.type == t and not (t == "Decision" and n.fm.get("status") == "superseded")]
        group.sort(key=lambda n: (str(n.fm.get("date") or ""), n.rel), reverse=t in ("Decision", "Journal"))
        if t == "Journal":
            group = group[:JOURNAL_IN_INDEX]
        if not group:
            continue
        lines += [f"## {FOLDERS[t]}", ""]
        for n in group:
            tag = ""
            if t == "Decision":
                tag = f" ({n.fm.get('date', '')})"
            if n.conflicts:
                tag += " (충돌 미해결)"
            desc = f": {n.description}" if n.description else ""
            lines.append(f"- [{n.title}]({n.rel}){tag}{desc}")
        lines.append("")
    rest = [n for n in notes if n.type not in TYPES]
    if rest:
        lines += ["## 기타", ""] + [f"- [{n.title}]({n.rel})" for n in rest] + [""]
    return lines


def render_index(v: Vault, notes) -> str:
    mine = [n for n in notes if n.repo == v.name]
    head = f"# {v.name} 목차 (자동 생성, 고치지 않음. 번복된 결정과 오래된 일지는 빠짐, grep으로 찾음)"
    return "\n".join([head, ""] + index_lines(mine))


# 2단 목차: vault 설정 index.topics 가 있으면 INDEX.md 에는 주제 표와 Project 만 두고,
# 주제별 목록은 .brain/index/ 에 둔다. .brain 은 노트로 읽지 않으므로 옛 도구도 건너뛴다

def index_topics(v: Vault) -> list[dict]:
    return [t for t in ((v.cfg.get("index") or {}).get("topics") or []) if t.get("name")]


def note_topic(n: Note, topics: list[dict]) -> str:
    """frontmatter topic 이 주제 이름이면 그것, 아니면 match 정규식이 처음 맞는 주제, 없으면 기타."""
    want = str(n.fm.get("topic") or "").strip()
    if any(t["name"] == want for t in topics):
        return want
    # 파일 이름과 repo 를 먼저 본다. 제목은 다른 프로젝트 이름을 곁들이는 일이 잦아 그다음에 본다
    for hay in (f"{n.rel} {n.fm.get('repo') or ''}", " ".join([n.title, *map(str, n.fm.get("aliases") or [])])):
        for t in topics:
            if t.get("match") and re.search(t["match"], norm(hay), re.I):
                return t["name"]
    return OTHER_TOPIC


def topic_slug(name: str) -> str:
    return re.sub(r"[^0-9a-z]+", "-", name.lower()).strip("-") or "other"


def sub_head(v: Vault, label: str) -> str:
    return f"# {v.name} 목차: {label} (자동 생성, 고치지 않음. 링크 경로는 vault 기준)"


def render_indexes(v: Vault, notes) -> dict[str, str]:
    """vault 안 경로 -> 목차 내용. 주제 설정이 없으면 INDEX.md 하나."""
    topics = index_topics(v)
    if not topics:
        return {"INDEX.md": render_index(v, notes)}
    limit = int((v.cfg.get("index") or {}).get("split_by_type_tokens") or TYPE_SPLIT_TOKENS)
    mine = [n for n in notes if n.repo == v.name]
    groups: dict[str, list[Note]] = {}
    for n in mine:
        groups.setdefault(note_topic(n, topics), []).append(n)
    scope = {t["name"]: t.get("desc", "") for t in topics} | {OTHER_TOPIC: "어느 주제 규칙에도 맞지 않은 노트"}
    files, rows = {}, []
    for name in [t["name"] for t in topics] + [OTHER_TOPIC]:
        group = groups.get(name)
        if not group:
            continue
        whole = index_lines(group)
        if estimate_tokens("\n".join(whole)) <= limit:
            rel = f"{INDEX_DIR}/{topic_slug(name)}.md"
            files[rel] = "\n".join([sub_head(v, name), ""] + whole)
            link = rel
        else:  # 큰 주제는 type 별로 한 번 더 나눈다
            parts = []
            for t in TYPES:
                body = index_lines([n for n in group if n.type == t])
                if body:
                    rel = f"{INDEX_DIR}/{topic_slug(name)}-{FOLDERS[t]}.md"
                    files[rel] = "\n".join([sub_head(v, f"{name} {FOLDERS[t]}"), ""] + body)
                    parts.append(f"{FOLDERS[t]} {rel}")
            link = ", ".join(parts)
        rows.append(f"| {name} | {len(group)} | {scope.get(name, '')} | {link} |")
    top = [f"# {v.name} 목차 (자동 생성, 고치지 않음)", "",
           "주제 표에서 질문에 맞는 하위 목차 1~2개를 골라 읽는다. 하위 목차의 노트 경로는 vault 기준이다. 못 찾으면 grep", "",
           "## 주제", "", "| 주제 | 노트 | 범위 | 하위 목차 |", "|---|---|---|---|", *rows, ""]
    top += index_lines([n for n in mine if n.type == "Project"])
    files["INDEX.md"] = "\n".join(top)
    return files


def write_indexes(vs: list[Vault]) -> list[str]:
    notes = load_notes(vaults())
    changed = []
    for v in vs:
        files = render_indexes(v, notes)
        stale = [p for p in (v.path / INDEX_DIR).glob("*.md") if f"{INDEX_DIR}/{p.name}" not in files]
        for p in stale:
            p.unlink()
        touched = bool(stale)
        for rel, text in files.items():
            p = v.path / rel
            if not p.exists() or p.read_text(encoding="utf-8") != text:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8", newline="\n")
                touched = True
        if touched:
            changed.append(v.name)
    return changed


def cmd_index(args) -> int:
    changed = write_indexes(vaults())
    print("INDEX.md 갱신: " + (", ".join(changed) if changed else "변경 없음"))
    return 0


# ---------- 충돌 해결 ----------
# 원칙: 기계적인 충돌(INDEX.md, 목록 필드, 겹치지 않는 줄)은 자동으로 합친다.
# 본문 같은 줄이 겹치면 양쪽을 모두 남긴 [!conflict] 블록으로 바꿔 push하고, 사람이 다음 세션에서 정리한다.

def show_stage(repo: Path, stage: int, f: str) -> str | None:
    r = git(repo, "show", f":{stage}:{f}")
    return r.stdout if r.returncode == 0 else None


def author(repo: Path, rev: str, f: str | None = None) -> dict:
    args = ["log", "-1", "--format=%an%x1f%ae%x1f%cI", rev] + (["--", f] if f else [])
    parts = git(repo, *args).stdout.strip().split("\x1f")
    return {"name": parts[0], "email": parts[1], "at": parts[2][:16].replace("T", " ")} if len(parts) == 3 else {}


def merge_value(b, o, t):
    """3-way 값 병합. (값, 충돌 여부). o=원격(먼저 올린 쪽), t=내 것."""
    if o == t:
        return o, False
    if o == b:
        return t, False
    if t == b:
        return o, False
    if isinstance(o, list) and isinstance(t, list):
        return o + [x for x in t if x not in o], False  # aliases 같은 목록은 합집합
    return o, True


def merge_fm(b_raw, o_raw, t_raw):
    """(frontmatter 원문, 충돌한 키 목록)"""
    if o_raw == t_raw or t_raw == b_raw:
        return o_raw, []
    if o_raw == b_raw:
        return t_raw, []
    b, o, t = (split_fm(f"---\n{x}\n---\n")[1] if x is not None else {} for x in (b_raw, o_raw, t_raw))
    out, clashes = {}, []
    for k in list(o) + [k for k in t if k not in o]:
        val, clash = merge_value(b.get(k), o.get(k), t.get(k))
        if clash:
            clashes.append((k, o.get(k), t.get(k)))
        if val is not None:
            out[k] = val
    return yaml.safe_dump(out, allow_unicode=True, sort_keys=False).rstrip("\n"), clashes


def merge_text(repo: Path, base: str, ours: str, theirs: str) -> tuple[str, int]:
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            p = Path(d) / name
            p.write_text(text, encoding="utf-8", newline="\n")
            paths.append(str(p))
        r = run(["git", "merge-file", "-p", "-L", "o", "-L", "b", "-L", "t", *paths], cwd=repo)
        return r.stdout, max(r.returncode, 0)


MARKER_RE = re.compile(r"^<<<<<<< o\n(.*?)^=======\n(.*?)^>>>>>>> t\n", re.S | re.M)


def to_callouts(text: str, cid: str, up: dict, me: dict) -> str:
    def quote(s):
        return "".join(f"> {line}".rstrip() + "\n" for line in s.splitlines())

    def repl(m):
        return (f"> [!conflict] {cid} 같은 줄을 동시에 고쳤습니다. 하나로 합친 뒤 이 블록을 지우세요\n"
                f"> **{up.get('name', '원격')} ({up.get('at', '')}, 먼저 올림)**\n{quote(m.group(1))}>\n"
                f"> **{me.get('name', '나')} ({me.get('at', '')})**\n{quote(m.group(2))}")
    return MARKER_RE.sub(repl, text)


def resolve_file(v: Vault, f: str, upstream: str) -> dict | None:
    """충돌 파일 하나를 정리해 작업 트리에 쓴다. 사람이 볼 충돌이면 기록을 돌려준다."""
    repo = v.path
    base, ours, theirs = (show_stage(repo, s, f) for s in (1, 2, 3))  # rebase 중: 2=원격, 3=내 커밋
    target = repo / f
    if f == "INDEX.md" or f.startswith(INDEX_DIR + "/"):
        target.write_text(ours or theirs or "", encoding="utf-8", newline="\n")  # 끝나고 다시 만든다
        return None
    if ours is None or theirs is None:  # 한쪽은 지우고 한쪽은 고침: 고친 쪽을 살린다
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(ours if ours is not None else theirs, encoding="utf-8", newline="\n")
        return None
    if not f.endswith(".md"):
        keep = target.with_name(f"{target.stem}.conflict-{socket.gethostname()}{target.suffix}")
        keep.write_text(theirs, encoding="utf-8", newline="\n")
        target.write_text(ours, encoding="utf-8", newline="\n")
        return None
    up, me = author(repo, upstream, f), author(repo, "REBASE_HEAD")
    stamp = datetime.now().strftime("%Y%m%d")
    cid = f"c-{stamp}-{hashlib.sha1(f'{f}{time.time()}'.encode()).hexdigest()[:6]}"
    bp, op, tp = (split_fm(x or "") for x in (base, ours, theirs))
    fm_raw, clashes = merge_fm(bp[0], op[0], tp[0])
    body, n = merge_text(repo, bp[2], op[2], tp[2])
    body = to_callouts(body, cid, up, me)
    if clashes:
        rows = "".join(f"> - {k}: {up.get('name', '원격')} {o!r}, {me.get('name', '나')} {t!r}\n" for k, o, t in clashes)
        body = f"\n> [!conflict] {cid} frontmatter 값이 다릅니다. 지금은 먼저 올린 값을 두었습니다\n{rows}" + body
    text = (f"---\n{fm_raw}\n---\n" if fm_raw is not None else "") + body
    target.write_text(text, encoding="utf-8", newline="\n")
    if not (n or clashes):
        return None
    _, fm, _, _ = split_fm(text)
    return {"id": cid, "vault": v.name, "path": f, "title": str(fm.get("title") or Path(f).stem),
            "owner": fm.get("owner"), "upstream": up, "mine": me}


def rebase_onto_upstream(v: Vault) -> tuple[list[dict], str | None]:
    upstream = git(v.path, "rev-parse", "@{u}").stdout.strip()  # rebase 중에는 HEAD가 브랜치를 떠나 @{u}가 안 풀린다
    rebase_mark(v.path).write_text(str(os.getpid()), encoding="utf-8")
    try:
        return rebase_steps(v, upstream)
    finally:
        rebase_mark(v.path).unlink(missing_ok=True)


def rebase_steps(v: Vault, upstream: str) -> tuple[list[dict], str | None]:
    found = []
    r = git(v.path, "rebase", "-q", upstream)
    for _ in range(50):
        if r.returncode == 0:
            return found, None
        files = [x for x in git(v.path, "diff", "--name-only", "--diff-filter=U").stdout.splitlines() if x]
        if not files:
            if not rebasing(v.path):
                return found, first_line(r.stderr or r.stdout)
            r = git(v.path, "rebase", "--skip")  # 합치고 나니 바뀐 것이 없는 커밋
            continue
        for f in files:
            rec = resolve_file(v, f, upstream)
            if rec:
                found.append(rec)
        git(v.path, "add", "-A")
        r = git(v.path, "rebase", "--continue")
    git(v.path, "rebase", "--abort")
    return [], "충돌 정리가 끝나지 않아 되돌림, 직접 확인 필요"


# ---------- Teams 알림 ----------

def person(v: Vault, email: str | None, name: str | None = None) -> dict | None:
    if not email:
        return None
    email = str(email)
    dom = v.cfg.get("email_domain") or ""
    if "@" not in email and dom:
        email = f"{email}@{dom}"
    m = (v.cfg.get("members") or {}).get(email)
    if m:
        return {"upn": m.get("upn") or email, "name": m.get("name") or name or email.split("@")[0]}
    if dom and email.endswith("@" + dom):
        return {"upn": email, "name": name or email.split("@")[0]}
    return {"upn": None, "name": name or email.split("@")[0]}


def web_url(remote: str, path: str) -> str:
    m = re.match(r"(?:https://|git@)github\.com[/:]([^/]+)/(.+?)(?:\.git)?$", remote or "")
    return f"https://github.com/{m.group(1)}/{m.group(2)}/blob/HEAD/{path}" if m else ""


def teams_card(v: Vault, rec: dict, remote: str) -> dict:
    roles = [("owner", person(v, rec.get("owner"))),
             ("직전 작성자", person(v, rec["upstream"].get("email"), rec["upstream"].get("name"))),
             ("겹친 사람", person(v, rec["mine"].get("email"), rec["mine"].get("name")))]
    seen, mentions, facts = set(), [], []
    for role, p in roles:
        if not p:
            continue
        tag = f"<at>{p['name']}</at>" if p["upn"] else p["name"]
        facts.append({"title": role, "value": tag})
        if p["upn"] and p["upn"] not in seen:
            seen.add(p["upn"])
            mentions.append({"type": "mention", "text": f"<at>{p['name']}</at>",
                             "mentioned": {"id": p["upn"], "name": p["name"]}})
    who = " ".join(m["text"] for m in mentions)
    url = web_url(remote, rec["path"])
    body = [{"type": "TextBlock", "text": f"{who} brain 노트 충돌, 정리가 필요합니다".strip(), "wrap": True, "weight": "Bolder"},
            {"type": "FactSet", "facts": [{"title": "노트", "value": f"{rec['title']} ({rec['vault']}/{rec['path']})"},
                                          {"title": "충돌 ID", "value": rec["id"]}, *facts]},
            {"type": "TextBlock", "wrap": True, "isSubtle": True,
             "text": "양쪽 내용을 모두 남겨 두었습니다. 셋 중 한 명이 Claude Code에서 /brain 으로 합친 안을 확인하고 정리하면 됩니다."}]
    card = {"type": "AdaptiveCard", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "version": "1.4",
            "body": body, "msteams": {"entities": mentions, "width": "Full"}}
    if url:
        card["actions"] = [{"type": "Action.OpenUrl", "title": "노트 열기", "url": url}]
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}


def notice_queue(repo: Path) -> Path:
    return repo / ".git" / "brain-notify.json"


def notify(v: Vault, recs: list[dict], pushed: bool) -> list[str]:
    """못 보낸 알림은 .git/brain-notify.json 에 남겨 다음 동기화 때 다시 보낸다."""
    pending_p = notice_queue(v.path)
    pending = json.loads(pending_p.read_text(encoding="utf-8")) if pending_p.exists() else []
    queue = pending + recs
    if not queue or not v.shared:
        return []
    if not pushed:  # 충돌 표시가 원격에 없으면 동료가 열어 볼 노트가 없다
        pending_p.write_text(json.dumps(queue, ensure_ascii=False), encoding="utf-8")
        return []
    hook = (v.cfg.get("teams") or {}).get("webhook") or ""
    dry = os.environ.get("BRAIN_NOTIFY_DRYRUN")
    problems, left = [], []
    if not hook and not dry:
        pending_p.unlink(missing_ok=True)
        return [f"{v.name}: Teams 웹훅이 없어 충돌 알림 {len(queue)}건 생략 (.brain/config.json teams.webhook)"]
    for rec in queue:
        payload = teams_card(v, rec, v.remote)
        if dry:
            with open(dry, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
            continue
        try:
            req = urllib.request.Request(hook, data=json.dumps(payload).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:
            left.append(rec)
            problems.append(f"{v.name}: Teams 알림 실패 {rec['id']} ({e}), 다음 동기화 때 다시 보냄")
    if left:
        pending_p.write_text(json.dumps(left, ensure_ascii=False), encoding="utf-8")
    else:
        pending_p.unlink(missing_ok=True)
    return problems


# ---------- sync ----------
# 시점(훅)마다 정책 하나를 쓴다. 정책 표는 POLICIES.
#   SessionStart  sync pull   : 로컬 변경 커밋, 받기, 합치기, 올리기, 미해결 충돌 안내
#   UserPromptSubmit sync fresh: 마지막 확인 뒤 5분이 지났고 작업 트리가 깨끗할 때만 fast-forward로 받기
#   Stop          sync push   : pull과 같되 올릴 커밋이나 밀린 알림이 없으면 네트워크 안 씀
#   brain 명령(visualize 등) 직전: fresh 정책에 max_age=0

@dataclass(frozen=True)
class Policy:
    commit_local: bool  # False면 작업 트리가 더러울 때 아무것도 하지 않는다
    network: Literal["always", "if_ahead", "if_stale"]
    integrate: Literal["full", "ff_only"]
    report_open_conflicts: bool
    lock_wait: float  # 같은 vault를 다른 실행이 동기화 중일 때 기다릴 초. 0이면 바로 건너뛴다


POLICIES = {
    "pull": Policy(commit_local=True, network="always", integrate="full", report_open_conflicts=True, lock_wait=10),
    "push": Policy(commit_local=True, network="if_ahead", integrate="full", report_open_conflicts=False, lock_wait=10),
    "fresh": Policy(commit_local=False, network="if_stale", integrate="ff_only", report_open_conflicts=False, lock_wait=0),
}
LOCK_STALE_SECONDS = 120


def dirty(repo: Path) -> bool:
    return bool(git(repo, "status", "--porcelain").stdout.strip())


def commit_local(repo: Path, msg: str | None = None) -> bool:
    if not dirty(repo):
        return False
    git(repo, "add", "-A")
    msg = msg or f"brain: {socket.gethostname()} {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    return git(repo, "commit", "-q", "-m", msg).returncode == 0


def counts(repo: Path) -> tuple[int, int]:
    r = git(repo, "rev-list", "--left-right", "--count", "HEAD...@{u}")
    if r.returncode != 0:
        return 0, 0
    a, b = r.stdout.split()
    return int(a), int(b)


def has_upstream(repo: Path) -> bool:
    return git(repo, "rev-parse", "--abbrev-ref", "@{u}").returncode == 0


def stamp(repo: Path) -> Path:
    return repo / ".git" / "brain-last-fetch"


def fetch(repo: Path, timeout=20) -> str | None:
    r = git(repo, "fetch", "-q", timeout=timeout)
    stamp(repo).write_text(str(time.time()), encoding="utf-8")
    return None if r.returncode == 0 else first_line(r.stderr)


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        return True  # Windows의 os.kill은 신호 0이어도 프로세스를 끝낸다. 시각 기준만 쓴다
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def lock_is_stale(p: Path, stale: float) -> bool:
    try:
        text, mtime = p.read_text(encoding="utf-8"), p.stat().st_mtime
    except OSError:
        return False  # 그사이 풀렸다. 다시 잡아 본다
    try:
        pid, at = text.split()
        return time.time() - float(at) > stale or not pid_alive(int(pid))
    except ValueError:  # 잡은 쪽이 아직 pid를 쓰기 전
        return time.time() - mtime > stale


def take_lock(p: Path, wait: float, stale: float = LOCK_STALE_SECONDS) -> bool:
    deadline = time.time() + wait
    while True:
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if lock_is_stale(p, stale):
                p.unlink(missing_ok=True)
            elif time.time() >= deadline:
                return False
            else:
                time.sleep(0.2)
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{os.getpid()} {time.time()}")
        return True


def release_lock(p: Path) -> None:
    try:
        mine = p.read_text(encoding="utf-8").split()[:1] == [str(os.getpid())]
    except OSError:
        return
    if mine:  # 오래 걸려 낡은 잠금으로 치워졌다면 지금 주인은 다른 실행이다
        p.unlink(missing_ok=True)


def rebasing(repo: Path) -> bool:
    return (repo / ".git" / "rebase-merge").exists() or (repo / ".git" / "rebase-apply").exists()


def rebase_mark(repo: Path) -> Path:
    """이 도구가 시작한 rebase라는 표시. 사람이 직접 하던 rebase와 구분한다."""
    return repo / ".git" / "brain-rebasing"


def needs_network(v: Vault, policy: Policy, max_age: float) -> bool:
    if policy.network == "if_ahead":
        return counts(v.path)[0] > 0 or notice_queue(v.path).exists()
    if policy.network == "if_stale":
        try:
            last = float(stamp(v.path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            last = 0
        return time.time() - last >= max_age
    return True


def fast_forward(v: Vault) -> list[str]:
    repo = v.path
    if fetch(repo, timeout=8):
        return []  # 프롬프트마다 도는 훅이라 네트워크 문제는 조용히 넘기고 Stop에서 다시 시도
    ahead, behind = counts(repo)
    if ahead or not behind:
        return []
    before = {n.id for n in load_notes([v]) if n.conflicts}
    git(repo, "merge", "-q", "--ff-only", "@{u}")
    return [f"{v.name}: 동료가 만든 충돌 표시가 들어옴 {n.rel}" for n in load_notes([v]) if n.conflicts and n.id not in before]


def merge_and_push(v: Vault) -> list[str]:
    repo, problems, recs, pushed = v.path, [], [], False
    for attempt in range(3):  # 동시에 push하면 한쪽이 거절된다. 다시 받아 합치고 올린다
        err = fetch(repo)
        if err:
            problems.append(f"{v.name}: fetch 실패 ({err})")
            break
        ahead, behind = counts(repo)
        if behind and not ahead:
            git(repo, "merge", "-q", "--ff-only", "@{u}")
        elif behind and ahead:
            found, err = rebase_onto_upstream(v)
            if err:
                problems.append(f"{v.name}: 합치기 실패, 직접 확인 필요 ({err})")
                break
            recs += found
            if write_indexes([v]):
                commit_local(repo, f"brain: INDEX.md 다시 생성 ({socket.gethostname()})")
        if counts(repo)[0] == 0:
            pushed = True
            break
        r = git(repo, "push", "-q", timeout=20)
        pushed = r.returncode == 0
        if pushed:
            break
        if attempt == 2:
            problems.append(f"{v.name}: push 실패 ({first_line(r.stderr)})")
    for rec in recs:
        problems.append(f"{v.name}: 충돌 {rec['id']} {rec['path']} (양쪽 내용을 남김, /brain 으로 정리)")
    return problems + notify(v, recs, pushed)


def sync_vault(v: Vault, policy: Policy, max_age: float) -> list[str]:
    repo, problems, lock = v.path, [], v.path / ".git" / "brain.lock"
    if not take_lock(lock, policy.lock_wait):
        return [f"{v.name}: 다른 동기화가 진행 중이라 건너뜀, 다음 동기화 때 올림"] if policy.lock_wait else []
    try:
        if rebasing(repo):
            if not rebase_mark(repo).exists():
                return [f"{v.name}: 직접 진행 중인 rebase가 있어 건너뜀, 끝낸 뒤 다음 동기화 때 올림"]
            git(repo, "rebase", "--abort")  # 표시가 남았으면 이 도구의 실행이 rebase 도중 죽은 것
            rebase_mark(repo).unlink(missing_ok=True)
        if dirty(repo):
            if not policy.commit_local:
                return []
            try:
                write_indexes([v])
            except Exception as e:  # 목차 실패가 동기화를 막지 않게
                problems.append(f"{v.name}: INDEX.md 갱신 실패 ({e})")
            commit_local(repo)
        if not has_upstream(repo) or not needs_network(v, policy, max_age):
            return problems
        if policy.integrate == "ff_only":
            return problems + fast_forward(v)
        return problems + merge_and_push(v)
    finally:
        release_lock(lock)


def sync_all(policy: Policy, max_age: float) -> list[str]:
    out = []
    for v in vaults():
        try:
            out += sync_vault(v, policy, max_age)
        except subprocess.TimeoutExpired:
            out.append(f"{v.name}: git 시간 초과, 네트워크 확인 필요")
    if policy.report_open_conflicts:
        open_ = [n for n in load_notes() if n.conflicts]
        out += [f"미해결 충돌 {n.repo}/{n.rel} ({', '.join(n.conflicts)}). /brain 으로 합친 안을 보여 주고 확인받아 정리" for n in open_]
    return out


def cmd_sync(args) -> int:
    """훅에서 돌기 때문에 실패해도 세션을 막지 않는다. 문제와 충돌, 후보 알림만 한 줄씩 출력한다."""
    if os.environ.get("BRAIN_DRAFTING"):
        return 0  # 후보 초안을 만드는 claude -p 안에서는 아무것도 하지 않는다
    lines = sync_all(POLICIES[args.direction], FRESH_SECONDS) + [auto_update(args.direction)]
    if args.direction in ("fresh", "pull"):
        lines.append(review_notice())
    for line in filter(None, lines):
        print(f"[brain] {line}")
    return 0


# ---------- search (초성) ----------

def chosung(ch: str) -> str:
    c = ord(ch)
    return CHO[(c - 0xAC00) // 588] if 0xAC00 <= c <= 0xD7A3 else ch.lower()


def fuzzy_contains(q: str, text: str) -> bool:
    """'ㄱㅎㅇ', '박ㅅ'처럼 초성과 완성형이 섞인 질의를 공백 무시하고 맞춘다."""
    q, t = q.replace(" ", ""), text.replace(" ", "")

    def same(a, b):
        return chosung(b) == a if a in CHO else a.lower() == b.lower()
    return any(all(same(a, b) for a, b in zip(q, t[i:i + len(q)])) for i in range(len(t) - len(q) + 1))


def cmd_search(args) -> int:
    """초성 질의 전용. 일반 키워드는 grep(rg)이 더 빠르고 정확하다."""
    q = " ".join(args.query).strip()
    paths = {v.name: v.path for v in vaults()}
    hits = [n for n in load_notes() if any(fuzzy_contains(q, s) for s in
            [n.title, n.path.stem, *(str(a) for a in n.fm.get("aliases") or [])])]
    if not hits:
        print("결과 없음" + ("" if any(ch in CHO for ch in q) else " (일반 키워드는 rg로 찾을 것)"))
    for n in hits:
        print(f"{paths[n.repo] / n.rel}\t[{n.repo}] {n.title}")
    return 0


# ---------- repo: 원격 이름(owner/name)으로 가리키기 ----------
# Source 노트의 repo 값은 모든 클론이 같이 쓰는 원격 이름이다. 이 컴퓨터의 클론 위치는 repos.json 캐시에 두고,
# 없거나 틀리면 찾는다. 찾기는 lint, review --scan, repo 명령만 한다. 훅(sync)은 캐시도 읽지 않는다.

REPOS = REGISTRY.parent / "repos.json"  # {owner/name 소문자: 이 컴퓨터의 클론 경로}
SLUG_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
HOME_PATH_RE = re.compile(r"(?:(?<![\w.~/-])~/|(?<![\w.])/(?:Users|home)/[^/\s]+/|\b[A-Za-z]:\\[Uu]sers\\)[\w.~/\\-]*", re.A)


def url_slug(url: str) -> str | None:
    """원격 주소(https, ssh://, git@host:owner/name, .git 유무)를 owner/name으로."""
    u = re.sub(r"\.git$", "", url.strip().rstrip("/"))
    if "://" not in u and ":" in u and not re.match(r"^[A-Za-z]:[\\/]", u):
        u = u.split(":", 1)[1]  # scp 형식. Windows 드라이브 경로는 제외
    parts = [p for p in re.split(r"[/\\]", u) if p]
    return "/".join(parts[-2:]) if len(parts) >= 2 else None


def origin_slug(d: Path) -> str | None:
    # remote get-url은 insteadOf를 펼친다. 노트에 남길 이름은 설정에 적힌 주소에서 읽는다
    r = git(d, "config", "--get", "remote.origin.url")
    return url_slug(r.stdout) if r.returncode == 0 else None


def is_clone(d: Path) -> bool:
    try:
        return (d / ".git").exists()
    except OSError:
        return False


def legacy_path(value: str) -> Path | None:
    """옛 형식(~/..., 절대경로, 홈 기준 상대경로)이면 그 경로. owner/name과 모양이 같은 홈 기준 경로는 그 클론이 있을 때만 옛 형식."""
    if value.startswith("~") or Path(value).is_absolute():
        return expand(value)
    if not SLUG_RE.match(value) or is_clone(HOME / value):
        return HOME / value
    return None


def subdirs(p: Path) -> list[Path]:
    try:
        return [c for c in p.iterdir() if c.is_dir() and not c.name.startswith(".") and c.name != "Library"]
    except OSError:
        return []


class Repos:
    """Source 노트 repo 값을 이 컴퓨터의 클론 경로로. search=False면 캐시만 보고 찾지 않는다."""

    def __init__(self, search: bool):
        self.search = search
        self.saved = {k.lower(): v for k, v in read_json(REPOS, {}).items()}
        self.memo: dict[str, Path | None] = {}
        self.found: dict[str, Path] | None = None  # 이번 실행에서 한 번 훑은 결과. 못 찾은 이름은 다음 실행에서 다시 찾는다

    def path(self, value) -> Path | None:
        value = str(value).strip()
        if value not in self.memo:
            self.memo[value] = self._resolve(value)
        return self.memo[value]

    def _resolve(self, value: str) -> Path | None:
        old = legacy_path(value)
        if old is not None:
            return old if is_clone(old) else None
        key = value.lower()
        cached = expand(self.saved[key]) if key in self.saved else None
        if cached and is_clone(cached) and (origin_slug(cached) or "").lower() == key:
            return cached
        if not self.search:
            return None
        hit = self.scan().get(key)
        if hit:
            self.remember(key, hit)
        return hit

    def scan(self) -> dict[str, Path]:
        """vault들의 부모 폴더, 캐시에 있는 repo들의 부모 폴더, 홈 아래 깊이 2까지의 클론을 origin 이름으로."""
        if self.found is None:
            top = subdirs(HOME)
            roots = {v.path.parent for v in vaults()} | {expand(p).parent for p in self.saved.values()}
            dirs = {*top, *(c for t in top for c in subdirs(t)), *(c for r in roots for c in subdirs(r))}
            self.found = {}
            for d in sorted(dirs):
                slug = origin_slug(d) if is_clone(d) else None
                if slug:
                    self.found.setdefault(slug.lower(), d)
        return self.found

    def remember(self, slug: str, path: Path) -> None:
        self.saved[slug.lower()] = short_home(path)
        write_json(REPOS, self.saved)


def repo_values(notes: list[Note]) -> list[tuple[Note, str]]:
    return [(n, str(n.fm["repo"]).strip()) for n in notes if n.type == "Source" and n.fm.get("repo")]


def migrate_rows(notes: list[Note]) -> list[tuple[Note, str, Path | None, str | None]]:
    """옛 형식 repo 값마다 (노트, 값, 클론, 새 이름). 클론이나 origin이 없으면 새 이름은 None."""
    rows = []
    for n, value in repo_values(notes):
        old = legacy_path(value)
        if old is None:
            continue
        slug = origin_slug(old) if is_clone(old) else None
        if slug and slug.lower() == value.lower():
            continue  # 홈 기준 경로와 원격 이름이 같다. 이미 이름으로 읽힌다
        rows.append((n, value, old if is_clone(old) else None, slug))
    return rows


def write_repo_value(n: Note, slug: str) -> None:
    text = n.path.read_text(encoding="utf-8")
    m = FM_RE.match(text)
    fm = re.sub(r"(?m)^repo:[^\r\n]*", lambda _: f"repo: {slug}", m.group(1), count=1)
    n.path.write_text(text[:m.start(1)] + fm + text[m.end(1):], encoding="utf-8")


def cmd_repo(args) -> int:
    repos = Repos(search=True)
    if args.action == "set":
        p = expand(args.path).resolve()
        if not SLUG_RE.match(args.slug) or not is_clone(p):
            print(f"brain repo set <owner/name> <클론 경로>: {args.slug} {short_home(p)}")
            return 1
        origin = origin_slug(p)
        if (origin or "").lower() != args.slug.lower():
            print(f"{short_home(p)}의 origin이 {origin or '없음'}이라 {args.slug}와 다름")
            return 1
        repos.remember(args.slug, p)
        print(f"{args.slug}: {short_home(p)}")
        return 0
    notes = load_notes()
    if args.action == "migrate":
        rows = migrate_rows(notes)
        for n, value, clone, slug in rows:
            if slug is None:
                print(f"{n.id}\t{value}\t그대로 ({'origin 없음' if clone else '이 컴퓨터에 클론 없음'})")
                continue
            print(f"{n.id}\t{value} -> {slug}")
            if args.write:
                write_repo_value(n, slug)
                repos.remember(slug, clone)
        todo = sum(slug is not None for *_, slug in rows)
        verb = "바꿈" if args.write else "바꿀 것 (--write로 씀)"
        print(f"{verb} {todo}개, 그대로 {len(rows) - todo}개")
        return 0
    values = {}
    for _, value in repo_values(notes):
        values.setdefault(value.lower(), value)
    for key in repos.saved:
        values.setdefault(key, key)
    found = 0
    for value in sorted(values.values(), key=str.lower):
        p = repos.path(value)
        found += p is not None
        old = " (옛 형식, brain repo migrate)" if legacy_path(value) is not None else ""
        print(f"{value}\t{short_home(p) if p else '-'}\t{'찾음' if p else '없음'}{old}")
    print(f"repo {len(values)}개: 찾음 {found}, 없음 {len(values) - found}")
    return 0


# ---------- lint ----------

def source_stale(n: Note, repos: Repos) -> str | None:
    repo, path, commit = n.fm.get("repo"), n.fm.get("path"), n.fm.get("commit")
    if not (repo and path and commit):
        return "origin=repo 이면 repo, path, commit 필요"
    local = repos.path(repo)
    if local is None:
        return None  # 이 컴퓨터에 없는 repo는 건너뜀
    ref = remote_ref(local) or "HEAD"  # 로컬에서 pull하지 않아도 머지된 변경을 잡는다
    r = git(local, "log", "--oneline", f"{commit}..{ref}", "--", str(path))
    if r.returncode != 0:
        return f"커밋 {commit}을 {repo}에서 찾지 못함"
    if r.stdout.strip():
        return f"원본이 그 뒤로 {len(r.stdout.strip().splitlines())}번 바뀜, 요약 갱신 필요"
    return None


def estimate_tokens(text: str) -> int:
    """대략치. 한글은 글자당 약 0.7토큰, 그 밖은 4글자당 1토큰으로 센다."""
    hangul = sum(1 for ch in text if "\uac00" <= ch <= "\ud7a3")
    return int(hangul * 0.7 + (len(text) - hangul) / 4)


def bigrams(s: str) -> set[str]:
    s = re.sub(r"[^0-9a-z가-힣]", "", unicodedata.normalize("NFC", s).lower())
    return {s[i:i + 2] for i in range(len(s) - 1)}


def format_warnings(n: Note) -> list[str]:
    """토큰을 아끼는 노트 형식 점검. 경고만 한다."""
    out = []
    desc = str(n.fm.get("description") or "").strip()
    if n.type != "Journal":
        if not desc:
            out.append("description 필요 (목차 한 줄이 답이 되게 결론을 씀)")
        elif len(desc) > DESC_CHAR_LIMIT:
            out.append(f"description {len(desc)}자, {DESC_CHAR_LIMIT}자 이내로")
        if desc:
            first = next((ln.strip() for ln in n.body.splitlines() if ln.strip() and not ln.strip().startswith("#")), "")
            a, d = bigrams(re.sub(r"^[-*]\s+", "", first)), bigrams(desc)
            if len(a) >= 4 and len(d) >= 4:
                overlap = max(len(a & d) / len(a), len(a & d) / len(d))
                if overlap >= DESC_OVERLAP_LIMIT:
                    out.append(f"본문 첫 줄이 description을 되풀이함 (겹침 {overlap:.2f}), description에 없는 내용부터 쓰기")
    body = n.body.strip()
    if len(body) > BODY_CHAR_LIMIT:
        out.append(f"본문 {len(body)}자, {BODY_CHAR_LIMIT}자를 넘으면 주제별로 나누기")
    h1 = H1_RE.search(n.body)
    if h1 and norm(h1.group(1)) == norm(n.title):
        out.append("본문 H1이 title과 같음, 지우기")
    if n.type == "Decision" and not re.search(r"^## 결정\s*$", n.body, re.M):
        out.append("Decision에 '## 결정' 절 필요")
    return out


def home_path_warning(n: Note) -> str | None:
    """공유 vault 노트의 로컬 경로. 코드 블록 안은 예시라서 보지 않는다."""
    hits = HOME_PATH_RE.findall(n.fm_text + "\n" + FENCE_RE.sub("", n.body))
    if not hits:
        return None
    more = f" 외 {len(hits) - 1}곳" if len(hits) > 1 else ""
    return f"다른 컴퓨터에서 안 맞는 경로 {hits[0]}{more}, repo 이름과 repo 안 경로로 (owner/name 의 docs/a.md)"


def cmd_lint(args) -> int:
    vs = vaults()
    shared = {v.name for v in vs if v.shared}
    notes = load_notes(vs)
    links = Links(notes)
    repos = Repos(search=True)
    errors, warns = [], []
    for n in notes:
        where = n.id
        if not n.rel.isascii() or " " in n.rel:
            errors.append(f"{where}: 파일 이름은 ASCII kebab-case (macOS NFD, Windows 금지 문자 문제)")
        if n.fm_error:
            errors.append(f"{where}: frontmatter 오류 {n.fm_error}")
            continue
        for cid in n.conflicts:
            errors.append(f"{where}: 미해결 충돌 {cid}")
        if n.type not in TYPES:
            errors.append(f"{where}: type은 {', '.join(TYPES)} 중 하나 (현재 {n.type})")
        for key in n.links:
            t = links.resolve(key, n.repo)
            if not t:
                warns.append(f"{where}: 깨진 링크 [[{key}]]")
            elif t.repo != n.repo and n.repo in shared:
                errors.append(f"{where}: 팀 vault에서 다른 vault로 링크 [[{key}]] -> {t.repo} (동료에게는 깨진 링크이고 제목이 드러남)")
        if n.type == "Decision":
            if not n.fm.get("date"):
                warns.append(f"{where}: Decision에 date 필요")
            if n.fm.get("status") == "superseded" and not (n.fm.get("superseded_by") and links.resolve(n.fm["superseded_by"], n.repo)):
                warns.append(f"{where}: superseded면 superseded_by에 새 결정 경로 필요")
        if n.type == "Source" and n.fm.get("origin") == "repo":
            msg = source_stale(n, repos)
            if msg:
                warns.append(f"{where}: {msg}")
        if n.repo in shared and (msg := home_path_warning(n)):
            warns.append(f"{where}: {msg}")
        warns += [f"{where}: {w}" for w in format_warnings(n)]
    for v in vs:
        topics = index_topics(v)
        for rel, text in render_indexes(v, notes).items():
            tokens = estimate_tokens(text)
            if tokens > INDEX_TOKEN_LIMIT:
                fix = "vault 설정 index.topics 로 2단 목차를 켤 때" if not topics else "주제 규칙을 더 나눌 때"
                warns.append(f"{v.name}/{rel}: 약 {tokens}토큰, {fix}")
        if topics:
            names = {t["name"] for t in topics}
            mine = [n for n in notes if n.repo == v.name]
            for n in mine:
                want = str(n.fm.get("topic") or "").strip()
                if want and want not in names:
                    warns.append(f"{n.id}: topic {want} 은 vault 설정 index.topics 에 없음 ({', '.join(sorted(names))})")
            other = sum(note_topic(n, topics) == OTHER_TOPIC for n in mine)
            if mine and other / len(mine) > OTHER_SHARE_LIMIT:
                warns.append(f"{v.name}: 주제 없는 노트 {other}개({other * 100 // len(mine)}%), frontmatter topic 이나 주제 규칙(match)을 더하기")
    for label, items in (("오류", errors), ("경고", warns)):
        for it in items:
            print(f"[{label}] {it}")
    print(f"노트 {len(notes)}개: 오류 {len(errors)}, 경고 {len(warns)}")
    return 1 if errors else 0


def cmd_conflicts(args) -> int:
    hits = [n for n in load_notes() if n.conflicts]
    for n in hits:
        print(f"{n.path}\t{', '.join(n.conflicts)}")
    if not hits:
        print("미해결 충돌 없음")
    return 0


# ---------- visualize ----------

VENDOR = {  # 한 번 받아 캐시에 두고, 그 뒤로는 네트워크 없이 HTML에 넣는다. 해시가 다르면 쓰지 않는다
    "three.min.js": ("https://cdn.jsdelivr.net/npm/three@0.159.0/build/three.min.js",
                     "7b1c5d75b28d9de15042e2b374f83566d8c7146697af8fdeb4558b0fb528a585"),
    "marked.umd.js": ("https://cdn.jsdelivr.net/npm/marked@18.3.0/lib/marked.umd.js",
                      "f8c7f128939415995e2219e8a84bec42fab27f5980d22e361339e6901da5eadf"),
    "purify.min.js": ("https://cdn.jsdelivr.net/npm/dompurify@3.5.0/dist/purify.min.js",
                      "f69a46022ab1f53e969c8ebbca98172c8995785a9b3be72ea4a12d25b1a1bf67"),
    "PretendardVariable.woff2": ("https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/variable/woff2/PretendardVariable.woff2",
                                 "9599f12fd42fc0bce1cd50b47a0c022e108d7aa64dd0d1bb0ed44f3282d900b4"),
    # 배경 사진: 용골자리 성운(VLT 적외선). ESO/T. Preibisch, CC BY 4.0. 출처는 화면 범례에 적는다
    "carina-eso1208a.jpg": ("https://cdn.eso.org/images/publicationjpg/eso1208a.jpg",
                            "d44f8ce638a097fd41f6cb3ac90c1a71a1ee5e1ab2bb722b04dcbdc1c2827096"),
}


def cache_root() -> Path:
    # XDG_CACHE_HOME을 직접 준 경우(테스트)는 Windows에서도 따른다. 안 그러면 테스트가 진짜 후보 캐시를 고친다
    base = os.environ.get("XDG_CACHE_HOME") or (os.environ.get("LOCALAPPDATA") if os.name == "nt" else None)
    return Path(base or HOME / ".cache") / "brain"


def vendor(name: str) -> bytes:
    url, sha = VENDOR[name]
    p = cache_root() / "vendor" / name
    if not p.exists() or hashlib.sha256(p.read_bytes()).hexdigest() != sha:
        data = urllib.request.urlopen(url, timeout=30).read()
        if hashlib.sha256(data).hexdigest() != sha:
            raise RuntimeError(f"{name} 해시가 다름, 받지 않음")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return p.read_bytes()


DATE_IN_TEXT_RE = re.compile(r"(?:^|(?<=\D))(20\d\d-[01]\d-[0-3]\d)(?!\d)")
EPOCH = date(1970, 1, 1)


def day_of(s: str) -> int | None:
    try:
        return (date.fromisoformat(s) - EPOCH).days
    except ValueError:
        return None


def note_days(nodes: list[dict], edges: list[dict], today: str) -> None:
    """노트마다 시작일(day)과 마지막 활동일(last)을 1970-01-01부터 센 날 수로 채운다. 그래프 화면과 안내 음성이 같이 쓴다.

    시작일은 frontmatter date, 없으면 본문에 적힌 가장 이른 날짜, 그것도 없으면 이웃 노트 시작일의 중앙값(두 번 돈다),
    끝내 없으면 전체 중앙값. 마지막 활동일은 본문에 적힌 가장 늦은 날짜(date보다 앞서면 date)."""
    idx = {n["id"]: i for i, n in enumerate(nodes)}
    adj = [set() for _ in nodes]
    for e in edges:
        a, b = idx.get(e["source"]), idx.get(e["target"])
        if a is not None and b is not None and a != b:
            adj[a].add(b); adj[b].add(a)
    for n in nodes:
        f = str((n["fm"] or {}).get("date") or "")[:10]
        ds = sorted(d for d in (day_of(m) for m in DATE_IN_TEXT_RE.findall((n["desc"] or "") + " " + (n["body"] or "")) if m <= today) if d is not None)
        fd = day_of(f) if re.fullmatch(r"20\d\d-\d\d-\d\d", f) and f <= today else None
        if fd is not None:
            n.update(day=fd, last=max([fd] + ds[-1:]), src="date")
        elif ds:
            n.update(day=ds[0], last=ds[-1], src="body")
        else:
            n.update(day=None, last=None, src=None)
    for _ in range(2):
        for i, n in enumerate(nodes):
            if n["day"] is None:
                ds = sorted(nodes[j]["day"] for j in adj[i] if nodes[j]["day"] is not None)
                if ds:
                    n.update(day=ds[len(ds) // 2], last=ds[len(ds) // 2], src="neighbor")
    ds = sorted(n["day"] for n in nodes if n["day"] is not None)
    mid = ds[len(ds) // 2] if ds else day_of(today)
    for n in nodes:
        if n["day"] is None:
            n.update(day=mid, last=mid, src="none")


def graph_data(vs: list[Vault]) -> dict:
    notes = load_notes(vaults())
    names = {v.name for v in vs}
    links = Links(notes)
    shown = [n for n in notes if n.repo in names]
    ids = {n.id for n in shown}
    edges, resolve = [], {}
    for n in shown:
        for key in n.links:
            t = links.resolve(key, n.repo)
            if t and t.id in ids and t.id != n.id:
                edges.append({"source": n.id, "target": t.id, "kind": "link"})
        by = n.fm.get("superseded_by")
        t = links.resolve(by, n.repo) if by else None
        if t and t.id in ids:
            edges.append({"source": n.id, "target": t.id, "kind": "supersede"})
    for key, n in links.all.items():
        if n.id in ids:
            resolve[key] = n.id
    for v in names:
        for key, n in links.by_vault.get(v, {}).items():
            resolve[f"{v}\x1f{key}"] = n.id
    nodes, repos = [], Repos(search=False)
    for n in shown:
        stale = source_stale(n, repos) if n.type == "Source" and n.fm.get("origin") == "repo" else None
        nodes.append({"id": n.id, "vault": n.repo, "title": n.title, "type": n.type or "기타", "rel": n.rel,
                      "status": n.fm.get("status"), "conflict": bool(n.conflicts), "stale": stale,
                      "desc": n.description, "body": n.body,
                      "fm": json.loads(json.dumps(n.fm, ensure_ascii=False, default=str))})
    uniq = {(e["source"], e["target"], e["kind"]): e for e in edges}
    built = datetime.now()
    note_days(nodes, list(uniq.values()), built.strftime("%Y-%m-%d"))
    g = {"nodes": nodes, "links": list(uniq.values()), "resolve": resolve,
            "vaults": [{"name": v.name, "title": v.cfg.get("title") or v.name, "shared": v.shared} for v in vs],
            "built": built.strftime("%Y-%m-%d %H:%M"), "today": day_of(built.strftime("%Y-%m-%d"))}
    note_signals(g)
    return g


# ---------- 안내 음성 ----------
# 화면에 이미 있는 숫자는 읽지 않는다. 여러 노트를 가로질러 봐야 나오는 판단과 할 일만 말한다:
# 열 때 브리핑(이번 주 흐름, 낡았을 노트, 충돌과 후보), 별을 열 때는 주의 신호가 있는 노트만 그 신호(note_signals).
# 대사는 빌드할 때 로컬 모델(voice.py)로 녹음해 캐시하고 HTML에는 소리만 넣는다. 키 규칙은 graph.html 의 say() 와 같다
VOICE = {"model": "Qwen3-TTS-12Hz-1.7B-Base", "ref": "voice/ref.wav", "rev": 2}  # rev: voice.py 녹음 방식이 바뀌면 올려 다시 녹음한다
_DIG, _UNIT = "영일이삼사오육칠팔구", ["", "십", "백", "천"]
_NATIVE = ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉"]
_NATIVE10 = ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"]


def ko_num(n: int) -> str:
    """숫자를 한자어 수로 읽는다(818 -> 팔백십팔)"""
    def under(q: int) -> str:  # 1~9999. 십, 백, 천 앞의 일은 읽지 않는다
        return "".join(("" if d == 1 and k else _DIG[d]) + _UNIT[k] for k, d in ((3, q // 1000), (2, q // 100 % 10), (1, q // 10 % 10), (0, q % 10)) if d)
    if n == 0:
        return "영"
    man, rest = divmod(n, 10000)
    return ((("" if man == 1 else under(man)) + "만") if man else "") + (under(rest) if rest else "")


def ko_count(n: int) -> str:
    """'개', '건' 앞에 붙는 수. 100 미만은 고유어(다섯 개, 스무 개), 그 위는 한자어(백이십 개)"""
    if 0 < n < 100:
        t, o = divmod(n, 10)
        return ("스무" if t == 2 and o == 0 else _NATIVE10[t]) + _NATIVE[o]
    return ko_num(n)


def short_title(t: str) -> str:
    return re.sub(r"\s*\([^)]*\)", "", t).split(" - ")[0].strip()


def note_signals(g: dict) -> None:
    """노트마다 화면 숫자로는 알 수 없는 주의 신호 하나를 node["signal"] 에 넣는다(없으면 빈 문자열). 패널과 안내 음성이 같이 쓴다.
    근거가 된 노트가 있으면 node["signal_ref"] 에 그 id를 넣어 패널이 링크로 보여 준다.

    우선순위: 풀리지 않은 충돌, 원본 문서 변경(repo Source), 대체된 결정, 이 노트가 가리키는 노트가 2주 넘게 나중에 바뀜.
    마지막 것은 허브(연결 20개 초과)와 일지를 빼고 본다. 허브는 늘 바뀌어 거의 모든 이웃에 신호가 붙고, 일지는 지난 일의 기록이라 어긋나지 않는다"""
    nodes = g["nodes"]
    idx = {n["id"]: i for i, n in enumerate(nodes)}
    deg, cites, supersede = [0] * len(nodes), [[] for _ in nodes], {}
    for e in g["links"]:
        a, b = idx.get(e["source"]), idx.get(e["target"])
        if a is None or b is None or a == b:
            continue
        deg[a] += 1; deg[b] += 1
        if e.get("kind") == "supersede":
            supersede[a] = b
        else:
            cites[a].append(b)
    for i, n in enumerate(nodes):
        n["signal"], n["signal_ref"] = "", None
        if n.get("conflict"):
            n["signal"] = "이 노트에는 아직 풀리지 않은 충돌이 있습니다."
        elif n.get("stale"):
            n["signal"] = "원본 문서가 바뀌었습니다. 다시 읽어 올 때입니다."
        elif i in supersede:
            n["signal"], n["signal_ref"] = "이 결정은 다른 결정으로 대체됐습니다.", nodes[supersede[i]]["id"]
        else:
            gap, j = max(((nodes[j]["last"] - n["last"], j) for j in cites[i] if deg[j] <= 20 and nodes[j]["type"] != "Journal"), default=(0, -1))
            if gap >= 14 and n["type"] != "Journal":
                n["signal"] = f"이 노트가 가리키는 노트가 {gap}일 뒤에 바뀌었습니다. 내용이 어긋났는지 확인해 보세요."
                n["signal_ref"] = nodes[j]["id"]


def voice_lines(g: dict, pending_count: int = 0, hour: int = 9) -> dict[str, str]:
    nodes, today = g["nodes"], g["today"]
    idx = {n["id"]: i for i, n in enumerate(nodes)}
    age = [max(0, today - n["last"]) for n in nodes]
    nb = [set() for _ in nodes]
    for e in g["links"]:
        a, b = idx.get(e["source"]), idx.get(e["target"])
        if a is not None and b is not None and a != b:
            nb[a].add(b); nb[b].add(a)
    deg = [len(s) for s in nb]
    recent = [i for i in range(len(nodes)) if age[i] <= 7]
    greet = "좋은 아침입니다." if hour < 11 else "좋은 오후입니다." if hour < 18 else "좋은 저녁입니다."
    brief = [greet]
    if recent:
        # 바뀐 노트를 가장 가까운 프로젝트 노트로 모아 이번 주 작업이 몰린 곳을 찾는다
        hub = {}
        for i in recent:
            projs = [j for j in nb[i] | {i} if nodes[j]["type"] == "Project"]
            if projs:
                h = max(projs, key=lambda j: (j == i, deg[j]))
                hub[h] = hub.get(h, 0) + 1
        top = [h for h, c in sorted(hub.items(), key=lambda x: -x[1]) if c >= 2][:2]
        brief.append(f"최근 일주일 동안 노트 {ko_count(len(recent))} 개가 바뀌었습니다.")
        if top:
            brief.append("작업은 " + ", ".join(short_title(nodes[h]["title"]) for h in top) + " 쪽에 몰렸습니다.")
    else:
        brief.append("최근 일주일 동안 바뀐 노트는 없습니다.")
    # 2주 넘게 그대로인데 이어진 노트들이 그 뒤에 바뀐 노트: 낡았을 가능성이 가장 큰 곳
    stale = max(((sum(1 for j in nb[i] if nodes[j]["last"] > nodes[i]["last"] and age[j] <= 14), i) for i in range(len(nodes)) if age[i] >= 14),
                default=(0, -1))
    if stale[0] >= 3:
        i = stale[1]
        brief.append(f"다만 {short_title(nodes[i]['title'])} 노트는 {ko_num(age[i])}일째 그대로인데, 그사이 이어진 노트 {ko_count(stale[0])} 개가 바뀌었습니다. 먼저 보실 만합니다.")
    conflicts = sum(1 for n in nodes if n.get("conflict"))
    todo = [f"풀리지 않은 충돌 {ko_count(conflicts)} 건" if conflicts else "", f"확인을 기다리는 후보 {ko_count(pending_count)} 건" if pending_count else ""]
    todo = [t for t in todo if t]
    if todo:
        brief.append(("과 ".join(todo) if len(todo) == 2 else todo[0]) + "이 있습니다.")
    lines = {"boot": " ".join(brief), "note:none": "특이 사항 없습니다."}

    for i, n in enumerate(nodes):
        if n.get("signal"):
            lines["note:" + n["id"]] = re.sub(r"\d+(?=일)", lambda m: ko_num(int(m[0])), n["signal"])  # 패널은 숫자, 소리는 한글 수
    return lines


def voice_clips(lines: dict[str, str]) -> dict:
    """대사마다 캐시된 소리(base64)를 {"keys": 키 -> 소리 이름, "clips": 소리 이름 -> base64} 로 돌려준다. 캐시에 없는 대사만 voice.py 한 번으로 녹음한다. 실패하면 있는 것만"""
    vdir = cache_root() / "voice"
    ref = hashlib.sha256((TOOL_DIR / VOICE["ref"]).read_bytes()).hexdigest()[:12] if (TOOL_DIR / VOICE["ref"]).exists() else ""
    tag = lambda text: hashlib.sha256(json.dumps([VOICE, ref, text], ensure_ascii=False).encode()).hexdigest()[:20]
    found = lambda h: next((p for p in (vdir / f"{h}.mp3", vdir / f"{h}.wav") if p.exists()), None)
    # 브리핑을 먼저 녹음해 중간에 끊겨도 가장 쓸모 있는 대사가 남게 한다
    missing = sorted({tag(t): t for t in lines.values() if not found(tag(t))}.items(), key=lambda kv: kv[1] != lines.get("boot"))
    if missing:
        print(f"안내 음성 {len(missing)}개를 녹음합니다. 처음에는 모델 약 4.5GB를 받습니다. 빨리 열려면 --no-voice")
        req = {"out": str(vdir), "items": [{"key": k, "text": t} for k, t in missing], "progress": os.environ.get("BRAIN_PROGRESS_FILE")}
        # 모델 라이브러리가 표준 오류에 내는 경고와 내려받기 막대는 숨기고 "녹음 N/M" 줄만 보여 준다. 실패하면 마지막 몇 줄을 보여 준다
        tail: list[str] = []
        try:
            with subprocess.Popen(["uv", "run", "--quiet", "--script", str(TOOL_DIR / "voice.py")], stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) as proc:
                proc.stdin.write(json.dumps(req, ensure_ascii=False)); proc.stdin.close()
                for line in proc.stderr:
                    if line.startswith("녹음 "):
                        print(line.rstrip(), flush=True)
                    tail = (tail + [line.rstrip()])[-5:]
            if proc.returncode:
                raise subprocess.CalledProcessError(proc.returncode, "voice.py")
        except (OSError, subprocess.SubprocessError) as e:
            print(f"안내 음성을 다 만들지 못했습니다. 녹음된 것만 넣습니다 ({type(e).__name__})", *tail, sep="\n")
    # 같은 문장을 말하는 노트가 많아 소리는 한 벌만 넣고 키는 그 소리를 가리키게 한다
    keys, clips = {}, {}
    for key, text in lines.items():
        h = tag(text)
        p = found(h)
        if p:
            keys[key] = h
            clips.setdefault(h, ("audio/mpeg;base64," if p.suffix == ".mp3" else "audio/wav;base64,") + base64.b64encode(p.read_bytes()).decode("ascii"))
    return {"keys": keys, "clips": clips}


def cmd_visualize(args) -> int:
    sync_all(POLICIES["fresh"], max_age=0)
    vs = vaults(args.vault)
    if not vs:
        print("보여 줄 vault가 없습니다 (brain vault list)")
        return 1
    tpl = (TOOL_DIR / "graph.html").read_text(encoding="utf-8")
    g = graph_data(vs)
    if not args.no_voice:
        try:
            waiting = len(pending())
        except (OSError, ValueError, KeyError):
            waiting = 0
        g["voice"] = voice_clips(voice_lines(g, waiting, datetime.now().hour))
    data = json.dumps(g, ensure_ascii=False).replace("</", "<\\/")
    js = "\n".join(vendor(n).decode("utf-8").replace("</script", "<\\/script") for n in VENDOR if n.endswith(".js"))
    font = base64.b64encode(vendor("PretendardVariable.woff2")).decode("ascii")
    try:
        bg = base64.b64encode(vendor("carina-eso1208a.jpg")).decode("ascii")
    except (OSError, RuntimeError) as e:
        print(f"배경 사진을 받지 못해 배경 없이 그립니다 ({e})")
        bg = ""
    html = tpl.replace("/*FONT*/", font).replace("/*BG*/", bg).replace("/*VENDOR*/", js).replace("/*DATA*/null", data)
    out = Path(args.out) if args.out else Path(tempfile.gettempdir()) / "brain-graph.html"
    out.write_text(html, encoding="utf-8")
    print(f"그래프: {out}")
    if not args.no_open:
        webbrowser.open(out.resolve().as_uri())
    return 0


# ---------- review: 후보 제안 ----------
# 결론이 굳은 신호에서 capture 후보를 만들고, 사람이 /brain review 로 확인한 것만 쓴다.
#   개발: Source 노트가 가리키는 repo의 원격 기본 브랜치에 들어간 docs 변경(머지가 신호)
#   대화: 30분 동안 바뀌지 않은 Claude Code 대화 기록(조용해짐이 신호). claude -p 로 초안을 만든다
# 무거운 일(fetch, 초안)은 분리된 "review --scan" 프로세스가 하고, 훅은 캐시만 읽어 한 줄을 알린다.
# 후보는 vault 밖 로컬 캐시에 둔다. 확인 전 후보에는 어느 vault에도 넣으면 안 될 내용이 섞일 수 있다.
#   scan.json    scan만 쓴다: 개발 후보(매번 다시 계산), 대화별 초안과 어디까지 읽었는지
#   decided.json review --done/--reject 만 쓴다: 처리한 후보 id. 다시 띄우지 않는다
#   notified.json 훅만 쓴다: 세션별로 마지막에 알린 후보 수
#   drafts.jsonl 초안 호출마다 한 줄(토큰, 비용)

REVIEW_CFG = REGISTRY.parent / "review.json"
# auto: 훅이 띄운 후보를 Claude가 기록할지 거절할지 스스로 정해 처리한다. false면 표로 묻는다
REVIEW_DEFAULTS = {"enabled": True, "auto": True, "quiet_minutes": 30, "drafts_per_scan": 5, "model": "haiku",
                   # 후보를 세션에 띄우는 조건: 이만큼 쌓였거나, 가장 오래된 후보가 이만큼 기다렸을 때.
                   # 한 번 띄우면 gap 동안은 어느 세션에도 다시 띄우지 않는다(그 사이 count만큼 더 쌓이면 띄운다)
                   "surface_count": 5, "surface_age_hours": 4, "surface_gap_hours": 4}
SCAN_EVERY = 300
REPO_FETCH_SECONDS = 300
SCAN_LOCK_STALE = 3600
DRAFT_TIMEOUT = 180
DRAFT_ATTEMPTS = 3
DRAFT_CHAR_LIMIT = 60000  # 약 4만 토큰. 넘으면 앞부분부터 버린다
CLAUDE_CHAR_LIMIT = 1500  # Claude 답 하나에서 읽는 앞부분. 결론은 보통 앞에 있다
NOTE_TYPES = ["Decision", "Project", "Concept", "Person", "Org"]
KIND_LABEL = {"update": "갱신", "move": "옮김", "delete": "삭제", "new-doc": "새 문서", "decision": "결정", "fact": "사실"}
PR_RE = re.compile(r"\(#(\d+)\)")
TAG_RE = re.compile(r"<(system-reminder|local-command-stdout|local-command-stderr|local-command-caveat|command-name|command-message)>.*?</\1>", re.S)
EXCLUDE_RE = re.compile(r"(넣|적|담)지 않")


def read_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(p: Path, data) -> None:
    """임시 파일에 쓰고 바꿔 넣는다. 읽는 쪽(훅)이 반쯤 쓴 파일을 보지 않게."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def cand_dir() -> Path:
    return cache_root() / "candidates"


def review_cfg() -> dict:
    saved = read_json(REVIEW_CFG, {})
    if "since" not in saved:  # 처음 돈 시각부터 읽는다. 켜자마자 옛 기록을 한꺼번에 읽지 않게
        saved["since"] = datetime.now().isoformat(timespec="seconds")
        write_json(REVIEW_CFG, saved)
    return {**REVIEW_DEFAULTS, **saved}


# 신호 1. 원격 기본 브랜치에 들어간 docs 변경

def remote_ref(repo: Path) -> str | None:
    """원격 기본 브랜치 이름. 5분 안에 받은 repo는 다시 받지 않는다. 받기 실패면 있던 원격 기준으로."""
    p = cache_root() / "fetched.json"
    seen = read_json(p, {})
    if time.time() - seen.get(str(repo), 0) >= REPO_FETCH_SECONDS:
        try:
            git(repo, "fetch", "-q", "origin", timeout=20)
        except subprocess.TimeoutExpired:
            pass
        seen[str(repo)] = time.time()  # 실패해도 남긴다. 오프라인에서 매번 20초씩 기다리지 않게
        write_json(p, seen)
    for ref in ("origin/HEAD", "origin/main", "origin/master"):
        if git(repo, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}").returncode == 0:
            return ref
    return None


def last_commit(repo: Path, ref: str, path: str, *flags) -> tuple[str, int, str]:
    """(짧은 해시, 커밋 시각, 제목)"""
    out = git(repo, "log", "-1", "--format=%h%x1f%ct%x1f%s", *flags, ref, "--", path).stdout.strip().split("\x1f", 2)
    return (out[0], int(out[1]), out[2]) if len(out) == 3 else ("", 0, "")


def name_status(repo: Path, a: str, b: str, *paths) -> list[list[str]]:
    """git diff --name-status -M 결과를 [상태, 경로, (새 경로)] 목록으로. -z라 한글 경로도 그대로."""
    out = git(repo, "diff", "-z", "--name-status", "-M", a, b, "--", *paths).stdout.split("\0")
    rows, i = [], 0
    while i < len(out) - 1:
        n = 3 if out[i][:1] in "RC" else 2
        rows.append(out[i:i + n])
        i += n
    return rows


def repo_candidates(repo: Path, ref: str, notes: list[Note], since: float) -> list[dict]:
    out, covered = [], {str(n.fm["path"]) for n in notes}
    for n in notes:
        path, commit = str(n.fm["path"]), str(n.fm["commit"])
        log = git(repo, "log", "--format=%h%x1f%s", f"{commit}..{ref}", "--", path)
        if log.returncode != 0 or not log.stdout.strip():
            continue  # 바뀌지 않았거나 commit을 못 찾음(lint가 알림)
        subjects = [line.split("\x1f", 1)[1] for line in log.stdout.splitlines()]
        c = {"source": "repo", "vault": n.repo, "note": n.rel, "title": n.title, "description": n.description,
             "repo": short_home(repo), "path": path, "ref": ref, "commit": last_commit(repo, ref, path)[0],
             "prs": sorted({f"#{m}" for s in subjects for m in PR_RE.findall(s)}, key=lambda s: int(s[1:])),
             "subjects": subjects[:5]}
        if git(repo, "cat-file", "-e", f"{ref}:{path}").returncode == 0:
            c["kind"] = "update"
        else:
            moved = next((row[2] for row in name_status(repo, commit, ref) if row[0][:1] == "R" and row[1] == path), "")
            c.update(kind="move" if moved else "delete", new_path=moved)
            if moved:
                covered.add(moved)
                c["commit"] = last_commit(repo, ref, moved)[0]
        out.append(c)
    # 새 문서: 이 repo의 가장 최근 Source 노트 commit 뒤에 docs/에 생긴 문서. 이 기능을 켠 뒤의 머지만 본다
    # (그 전부터 연결하지 않은 문서는 ingest에서 고르지 않은 것이라 한꺼번에 띄우지 않는다)
    stamps = {str(n.fm["commit"]): git(repo, "log", "-1", "--format=%ct", str(n.fm["commit"])).stdout.strip() for n in notes}
    newest = max((c for c in stamps if stamps[c].isdigit()), key=lambda c: int(stamps[c]), default=None)
    if newest:
        vault = max({n.repo for n in notes}, key=lambda v: sum(n.repo == v for n in notes))
        for row in name_status(repo, newest, ref, "docs/"):
            path = row[-1]
            if row[0] != "A" or not path.endswith(".md") or path in covered:
                continue
            sha, at, subject = last_commit(repo, ref, path, "--diff-filter=A")
            if at < since:
                continue
            out.append({"source": "repo", "kind": "new-doc", "vault": vault, "note": "", "title": path,
                        "description": "", "repo": short_home(repo), "path": path, "ref": ref, "commit": sha,
                        "prs": [f"#{m}" for m in PR_RE.findall(subject)], "subjects": [subject]})
    for c in out:
        key = f"{c['kind']}|{c['vault']}|{c['note'] or c['path']}|{c['commit']}"
        c["id"] = "r-" + hashlib.sha1(f"{c['repo']}|{key}".encode()).hexdigest()[:10]
    return out


def scan_sources(since: float) -> list[dict]:
    by_repo: dict[Path, list[Note]] = {}
    repos = Repos(search=True)
    for n in load_notes():
        if n.type == "Source" and n.fm.get("origin") == "repo" and n.fm.get("repo") and n.fm.get("path") and n.fm.get("commit"):
            local = repos.path(n.fm["repo"])
            if local is not None:  # 이 컴퓨터에 없는 repo는 건너뜀
                by_repo.setdefault(local, []).append(n)
    out = []
    for repo, notes in by_repo.items():
        ref = remote_ref(repo)
        if ref:
            out += repo_candidates(repo, ref, notes, since)
    return out


# 신호 2. 조용해진 대화

def projects_dir() -> Path:
    """Claude Code 대화 기록 폴더. BRAIN_PROJECTS는 시험용으로 기록 위치만 바꿀 때(로그인 설정은 그대로)."""
    if os.environ.get("BRAIN_PROJECTS"):
        return Path(os.environ["BRAIN_PROJECTS"])
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or HOME / ".claude") / "projects"


def message_text(d: dict) -> str:
    c = (d.get("message") or {}).get("content")
    parts = [c] if isinstance(c, str) else [x.get("text", "") for x in c or [] if isinstance(x, dict) and x.get("type") == "text"]
    text = TAG_RE.sub("", "\n".join(parts))
    return re.sub(r"</?command-args>", "", text).strip()


def read_transcript(p: Path, start: int) -> tuple[list[tuple[str, str]], int, dict]:
    """(start 줄부터의 사용자와 Claude의 글, 전체 줄 수, 세션 정보). 도구 입력과 결과, subagent, 요약은 뺀다."""
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    turns, meta = [], {}
    for i, line in enumerate(lines):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta") or d.get("isCompactSummary"):
            continue
        text = message_text(d)
        if not text:
            continue
        meta.setdefault("started", str(d.get("timestamp", ""))[:16].replace("T", " "))
        if d["type"] == "user":
            meta.setdefault("first", text[:80])
        if i >= start:
            turns.append(("사용자" if d["type"] == "user" else "Claude", text))
    return turns, len(lines), meta


def render_turns(turns: list[tuple[str, str]]) -> str:
    rows = [f"[{who}] {text if who == '사용자' else text[:CLAUDE_CHAR_LIMIT]}" for who, text in turns]
    kept, size = [], 0
    for row in reversed(rows):  # 결론은 뒤에 있으니 넘치면 앞을 버린다
        if kept and size + len(row) > DRAFT_CHAR_LIMIT:
            kept.append("(앞부분 생략)")
            break
        kept.append(row)
        size += len(row)
    return "\n\n".join(reversed(kept))


DRAFT_PROMPT = """너는 Claude Code 대화 기록에서 지식 저장소(brain)에 남길 후보를 고른다. 노트를 쓰지 않고 후보 목록만 낸다.

남길 것: 대화에서 정해진 결정, 합의, 확인된 사실(실측 값, 설정, 위치, 사람과 역할). 사용자가 직접 말했거나 동의한 것, 실행해서 확인한 것만.
남기지 않을 것: 질문, 아직 검토 중인 안, 일반 지식, 코드나 문서를 열면 바로 알 수 있는 것, 진행 상황 보고, 도구를 쓴 과정, 사용자의 말투나 작업 선호, 대화 안에서 이미 brain에 기록했다고 한 것.
대화 길이로 거르지 않는다. 한두 마디에 결정이 났어도 낸다. 남길 것이 없으면 빈 목록을 낸다.
나중에 다른 대화에서 다시 찾아볼 만한 것만 고른다. final 후보는 한 대화에서 보통 0~3개, 많아야 5개. 작은 것 여러 개보다 묶어서 하나로 낸다.

결정이 대화 중에 바뀌었으면 마지막 결론만 status "final"로 내고, 바뀌기 전 결론은 status "reversed"로 따로 낸다. final 후보의 before에는 바뀌기 전 결론을 한 줄로 쓰고, 바뀐 적 없으면 빈 문자열로 둔다.

type: Decision(결정), Project(프로젝트 현황), Concept(쓰는 법, 함정), Person(사람), Org(조직).
vault: 아래 vault 목록의 scope와 "넣지 않는다" 규칙으로 고른다. 맞는 vault가 없거나 애매하면 "?".
title은 40자 이내, description은 결론을 80자 이내 한 문장으로, quote는 근거가 된 대화 한 줄을 그대로 100자 이내로 쓴다. 모두 한국어.

"이미 낸 후보"가 있으면 이어진 대화에 맞게 고친 전체 목록을 다시 낸다. "처리한 후보"는 다시 내지 않는다. 이어진 대화가 처리한 후보의 결론을 바꿨으면 새 후보로 낸다."""

DRAFT_SCHEMA = {"type": "object", "required": ["candidates"], "properties": {"candidates": {"type": "array", "items": {
    "type": "object", "required": ["type", "title", "vault", "description", "quote", "status", "before"],
    "properties": {"type": {"type": "string", "enum": NOTE_TYPES}, "title": {"type": "string"},
                   "vault": {"type": "string"}, "description": {"type": "string"}, "quote": {"type": "string"},
                   "status": {"type": "string", "enum": ["final", "reversed"]}, "before": {"type": "string"}}}}}}


def vault_brief(v: Vault) -> str:
    rules = []
    p = v.path / "CLAUDE.md"
    if p.exists():
        rules = [ln.strip(" -") for ln in p.read_text(encoding="utf-8").splitlines() if EXCLUDE_RE.search(ln)]
    return f"- {v.name}: {v.cfg.get('scope', '')}" + "".join(f"\n  - {r}" for r in rules)


def draft_input(vs: list[Vault], turns, mine: list[dict], done: list[dict]) -> str:
    parts = ["## vault 목록", *map(vault_brief, vs)]
    if mine:
        parts += ["", "## 이미 낸 후보"] + [f"- [{c['type']}] {c['title']}: {c['description']} ({c['status']})" for c in mine]
    if done:
        parts += ["", "## 처리한 후보"] + [f"- {c['title']}" for c in done]
    return "\n".join(parts + ["", "## 대화", render_turns(turns)])


def draft(text: str, model: str) -> tuple[list[dict], dict]:
    """claude -p 한 번. 훅, 플러그인, CLAUDE.md, 도구 없이(--safe-mode, --tools "") 기록도 남기지 않는다."""
    exe = shutil.which("claude")
    if not exe:
        raise FileNotFoundError("claude 명령이 없음")
    cmd = [exe, "-p", "--safe-mode", "--model", model, "--no-session-persistence", "--tools", "",
           "--output-format", "json", "--json-schema", json.dumps(DRAFT_SCHEMA), "--system-prompt", DRAFT_PROMPT,
           "stdin으로 받은 대화 기록에서 brain 후보를 골라라"]
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run(cmd, input=text, cwd=d, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=DRAFT_TIMEOUT, env={**os.environ, "BRAIN_DRAFTING": "1"})
    try:
        out = json.loads(r.stdout)
    except ValueError:
        raise RuntimeError(f"claude 출력이 JSON이 아님: {first_line(r.stdout or r.stderr)}")
    items = (out.get("structured_output") or {}).get("candidates")
    if out.get("is_error") or not isinstance(items, list):
        raise RuntimeError(f"claude 실패: {first_line(str(out.get('result')))}")
    u = out.get("usage") or {}
    usage = {"input_tokens": sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
             "output_tokens": int(u.get("output_tokens") or 0), "cost_usd": out.get("total_cost_usd") or 0}
    return items, usage


def clean_candidates(items: list, names: set[str], sid: str, info: dict) -> list[dict]:
    """모델 출력은 바깥 데이터다. 모양이 맞는 것만 남기고 길이를 자른다."""
    out = {}
    for it in items:
        if not isinstance(it, dict) or not str(it.get("title") or "").strip():
            continue
        title = str(it["title"]).strip()[:60]
        t = it.get("type") if it.get("type") in NOTE_TYPES else "Concept"
        cid = f"s-{sid[:8]}-" + hashlib.sha1(norm(title).encode()).hexdigest()[:6]
        out[cid] = {"id": cid, "source": "session", "kind": "decision" if t == "Decision" else "fact", "type": t,
                    "title": title, "vault": it.get("vault") if it.get("vault") in names else "?",
                    "description": str(it.get("description") or "")[:120], "quote": str(it.get("quote") or "")[:160],
                    "status": "reversed" if it.get("status") == "reversed" else "final",
                    "before": str(it.get("before") or "")[:120], **info}
    return list(out.values())


def quiet_transcripts(cfg: dict, sessions: dict) -> list[tuple[Path, float]]:
    since = datetime.fromisoformat(cfg["since"]).timestamp()
    cutoff = time.time() - cfg["quiet_minutes"] * 60
    out = []
    for p in projects_dir().glob("*/*.jsonl"):  # 하위 폴더의 subagent 기록은 빠진다
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        s = sessions.get(p.stem, {})
        if since <= m <= cutoff and s.get("mtime") != m and not (s.get("failed_mtime") == m and s.get("attempts", 0) >= DRAFT_ATTEMPTS):
            out.append((p, m))
    return sorted(out, key=lambda x: x[1], reverse=True)


def draft_session(p: Path, mtime: float, prev: dict, decided: dict, vs: list[Vault], model: str) -> dict:
    sid = p.stem
    turns, nlines, meta = read_transcript(p, prev.get("lines", 0))
    base = {"transcript": str(p), "mtime": mtime, "lines": nlines, "started": meta.get("started", ""), "first": meta.get("first", "")}
    if not turns:  # 이어진 부분에 글이 없음(도구 결과만 붙음). 지난 후보를 그대로 둔다
        return {**prev, **base}
    old = prev.get("candidates", [])
    items, usage = draft(draft_input(vs, turns, [c for c in old if c["id"] not in decided],
                                     [c for c in old if c["id"] in decided]), model)
    info = {"session": sid, "transcript": str(p), "started": base["started"], "first": base["first"]}
    fresh = clean_candidates(items, {v.name for v in vs}, sid, info)
    kept = [c for c in old if c["id"] in decided and c["id"] not in {f["id"] for f in fresh}]
    with open(cand_dir() / "drafts.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "session": sid, "chars": sum(len(t) for _, t in turns),
                             "candidates": len(fresh), **usage}, ensure_ascii=False) + "\n")
    return {**base, "candidates": fresh + kept}


def run_scan() -> str:
    cfg = review_cfg()
    d = cand_dir()
    d.mkdir(parents=True, exist_ok=True)
    lock = d / "scan.lock"
    if not take_lock(lock, 0, stale=SCAN_LOCK_STALE):
        return "다른 scan이 진행 중"
    try:
        scan = read_json(d / "scan.json", {})
        scan["scanned_at"] = datetime.now().isoformat(timespec="seconds")
        errors = []
        try:
            scan["repos"] = scan_sources(datetime.fromisoformat(cfg["since"]).timestamp())
        except Exception as e:  # 한 신호가 실패해도 다른 신호는 돈다
            errors.append(f"개발 후보: {e}")
        write_json(d / "scan.json", scan)
        sessions = scan.setdefault("sessions", {})
        for sid in [s for s, v in sessions.items() if v.get("transcript") and not Path(v["transcript"]).exists()]:
            del sessions[sid]  # Claude Code가 지운 기록(기본 30일)은 캐시에서도 뺀다. 훅이 읽는 파일이 계속 커지지 않게
        decided = read_json(d / "decided.json", {})
        vs = vaults()
        todo = quiet_transcripts(cfg, sessions)[:cfg["drafts_per_scan"]]
        for p, mtime in todo:
            prev = sessions.get(p.stem, {})
            try:
                sessions[p.stem] = draft_session(p, mtime, prev, decided, vs, cfg["model"])
            except FileNotFoundError as e:
                errors.append(str(e))
                break
            except (RuntimeError, subprocess.TimeoutExpired, OSError) as e:
                tries = prev.get("attempts", 0) + 1 if prev.get("failed_mtime") == mtime else 1
                sessions[p.stem] = {**prev, "failed_mtime": mtime, "attempts": tries}
                errors.append(f"{p.stem[:8]}: {first_line(str(e))}")
            write_json(d / "scan.json", scan)  # 하나 끝날 때마다 남긴다. 중간에 죽어도 다음 scan이 이어 간다
        scan["errors"] = errors
        write_json(d / "scan.json", scan)
        return f"개발 후보 {len(scan.get('repos', []))}개, 대화 {len(todo)}개 확인" + (f", 오류 {len(errors)}" if errors else "")
    finally:
        release_lock(lock)


# 알림과 확인

def pending() -> list[dict]:
    d = cand_dir()
    scan, decided = read_json(d / "scan.json", {}), read_json(d / "decided.json", {})
    items = list(scan.get("repos", []))
    for s in scan.get("sessions", {}).values():
        items += [c for c in s.get("candidates", []) if c.get("status") == "final"]
    return [c for c in items if c["id"] not in decided]


def start_scan() -> None:
    """훅을 붙잡지 않게 분리된 프로세스로 띄우고 기다리지 않는다."""
    stamp_p = cand_dir() / "last-scan"
    try:
        if time.time() - float(stamp_p.read_text(encoding="utf-8")) < SCAN_EVERY:
            return
    except (OSError, ValueError):
        pass
    stamp_p.parent.mkdir(parents=True, exist_ok=True)
    stamp_p.write_text(str(time.time()), encoding="utf-8")
    # DETACHED_PROCESS는 콘솔이 없어서 자식(uv의 python, git)마다 새 터미널 창이 떴다.
    kw = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
          else {"start_new_session": True})
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "review", "--scan"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, **kw)


def surface_due(items: list[dict], cfg: dict, now: float) -> str | None:
    """후보를 지금 세션에 띄울지 정한다. 띄울 이유를 돌려주고, 아니면 None."""
    seen_p, shown_p = cand_dir() / "seen.json", cand_dir() / "surfaced.json"
    seen = {c["id"]: read_json(seen_p, {}).get(c["id"], now) for c in items}  # 처음 본 시각. 대기에서 빠진 후보는 잊는다
    write_json(seen_p, seen)
    if not items:
        return None
    shown = read_json(shown_p, {})
    if now - shown.get("at", 0) < cfg["surface_gap_hours"] * 3600 and len(items) < shown.get("count", 0) + cfg["surface_count"]:
        return None
    waited = (now - min(seen.values())) / 3600
    if len(items) >= cfg["surface_count"]:
        why = f"{len(items)}개 쌓임"
    elif waited >= cfg["surface_age_hours"]:
        why = f"가장 오래된 후보가 {waited:.0f}시간 기다림"
    else:
        return None
    write_json(shown_p, {"at": now, "count": len(items)})
    return why


def review_notice() -> str | None:
    """조건이 찼을 때만 Claude에게 후보를 보여 주라고 알린다. 사용자가 /brain review를 직접 부르지 않아도 되게."""
    if not read_registry():
        return None
    cfg = review_cfg()
    if not cfg["enabled"]:
        return None
    start_scan()
    items = pending()
    why = surface_due(items, cfg, time.time())
    if not why:
        return None
    dev = sum(c["source"] == "repo" for c in items)
    head = f"브레인 후보 {len(items)}개 대기 (개발 {dev}, 대화 {len(items) - dev}, {why}). 사용자 요청을 먼저 끝내고, "
    if cfg["auto"]:
        return head + ("답변 끝에 /brain 스킬의 review 자동 처리 절차로 후보를 처리한다 "
                       "(기록, 거절을 스스로 정해 바로 처리하고 결과만 한 줄씩. vault 미정과 백링크가 있는 삭제만 묻기)")
    return head + "답변 끝에 /brain 스킬의 review 절차로 후보를 처리한다 (Source 노트 갱신과 옮김은 바로 기록, 나머지는 표로 묻기)"


def review_list() -> dict:
    scan = read_json(cand_dir() / "scan.json", {})
    out = []
    for c in pending():
        c = {k: v for k, v in c.items() if v not in ("", [], None) and k != "status"}
        out.append({"label": KIND_LABEL[c["kind"]], **c})
    return {"candidates": out, "scanned_at": scan.get("scanned_at"), "errors": scan.get("errors", [])}


def auto_merge_plan(cands: list[dict]) -> list[dict]:
    """제안대로 기록할 후보에 auto, 사람에게 물어야 할 후보에 hold(까닭)를 붙인다.
    vault가 정해지지 않은 후보와 백링크가 있는 노트를 지우는 후보만 멈춘다. 링크가 깨지거나 엉뚱한 vault에 push되면 되돌리기 어렵다."""
    vs = vaults()
    names = {v.name for v in vs}
    notes = load_notes(vs) if any(c.get("kind") == "delete" for c in cands) else []
    links = Links(notes)
    # 같이 지우는 노트끼리의 링크는 지운 뒤 남지 않으므로 세지 않는다
    gone = {f"{c['vault']}/{c.get('note')}" for c in cands if c.get("kind") == "delete"}
    out = []
    for c in cands:
        hold = None
        if c.get("vault") not in names:
            hold = f"vault 미정({c.get('vault') or '없음'})"
        elif c.get("kind") == "delete":
            target = next((n for n in notes if n.repo == c["vault"] and n.rel == c.get("note")), None)
            refs = [n.id for n in notes if target and n.id not in gone and any(links.resolve(k, n.repo) is target for k in n.links)]
            if refs:
                hold = f"백링크 {len(refs)}개: {', '.join(refs[:3])}"
        out.append({**c, **({"hold": hold} if hold else {"auto": True})})
    return out


def cmd_review(args) -> int:
    if args.auto_merge:
        data = review_list()
        data["candidates"] = auto_merge_plan(data["candidates"])
        print(json.dumps({"mode": "auto-merge", **data}, ensure_ascii=False, indent=1))
        return 0
    if args.scan:
        print(run_scan())
        return 0
    if args.auto or args.ask:
        saved = read_json(REVIEW_CFG, {})
        saved["auto"] = bool(args.auto)
        write_json(REVIEW_CFG, saved)
        print("훅이 띄운 후보: " + ("스스로 판단해 처리" if args.auto else "표로 묻기"))
        return 0
    if args.enable or args.disable:
        saved = read_json(REVIEW_CFG, {})
        saved["enabled"] = bool(args.enable)
        write_json(REVIEW_CFG, saved)
        print("후보 제안 " + ("켬" if args.enable else "끔"))
        return 0
    ids = args.done or args.reject
    if ids:
        known = {c["id"]: c for c in pending()}
        p = cand_dir() / "decided.json"
        decided = read_json(p, {})
        for i in ids:
            if i not in known:
                print(f"대기 후보에 없음: {i}")
                continue
            decided[i] = {"state": "done" if args.done else "rejected", "at": datetime.now().isoformat(timespec="seconds"),
                          "title": known[i]["title"]}
        write_json(p, decided)
        print(f"남은 후보 {len(pending())}개")
        return 0
    print(json.dumps(review_list(), ensure_ascii=False, indent=1))
    return 0


# ---------- setup ----------

def ensure_vaults(log):
    if not read_registry():
        log("등록된 vault가 없습니다. brain vault add <이름> <원격 주소> [경로] 로 추가하세요")
    for it in read_registry():
        path = expand(it["path"])
        if (path / ".git").exists():
            log(f"vault {it['name']}: 있음")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        r = run(["git", "clone", it["remote"], str(path)], timeout=300)
        log(f"vault {it['name']}: " + ("clone 완료" if r.returncode == 0 else f"clone 실패 {first_line(r.stderr)}"))
    for v in vaults():
        if v.shared:
            email = git(v.path, "config", "user.email").stdout.strip()
            if not person(v, email) or not person(v, email)["upn"]:
                log(f"vault {v.name}: git user.email({email})로는 Teams 멘션이 안 됩니다. "
                    f".brain/config.json members에 넣거나 회사 메일로 설정하세요")


def ensure_skill(log) -> None:
    src = TOOL_DIR / "skill" / "brain"
    dst = HOME / ".claude" / "skills" / "brain"
    if dst.exists() or dst.is_symlink():
        same = dst.resolve() == src.resolve()
        log("스킬: " + ("연결됨" if same else f"{dst}에 다른 것이 있어 건너뜀"))
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        dst.symlink_to(src, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        run(["cmd", "/c", "mklink", "/J", str(dst), str(src)])  # 관리자 권한 없이 되는 디렉터리 정션
    log(f"스킬: {dst} 연결")


def hook_cmd(direction: str) -> str:
    script = Path(__file__).resolve()
    try:
        shown = "$HOME/" + script.relative_to(HOME.resolve()).as_posix()
    except ValueError:
        shown = script.as_posix()
    return f'uv run --quiet --script "{shown}" sync {direction}'


HOOKS = (("SessionStart", "startup|resume", "pull", 30), ("UserPromptSubmit", None, "fresh", 10), ("Stop", None, "push", 30))


def ensure_hooks(log) -> None:
    p = HOME / ".claude" / "settings.json"
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    hooks = data.setdefault("hooks", {})
    added = []
    for event, matcher, direction, timeout in HOOKS:
        groups = hooks.setdefault(event, [])
        mine = [h for g in groups for h in g.get("hooks", []) if HOOK_MARK in h.get("command", "")]
        if mine:
            for h in mine:  # 도구 위치가 바뀌었으면 경로만 고친다
                if h["command"] != hook_cmd(direction):
                    h["command"] = hook_cmd(direction)
                    added.append(f"{event} 경로")
            continue
        group = {"hooks": [{"type": "command", "command": hook_cmd(direction), "timeout": timeout}]}
        if matcher:
            group = {"matcher": matcher, **group}
        groups.append(group)
        added.append(event)
    if added:
        if p.exists():
            shutil.copy2(p, p.with_name("settings.json.bak-brain"))
        p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    log("훅: " + (f"{', '.join(added)} 추가 (백업 settings.json.bak-brain)" if added else "등록됨"))


UPDATE_CFG = REGISTRY.parent / "update.json"
SELF_UPDATE_EVERY = {"pull": 0, "fresh": 3600}  # 세션 시작마다, 대화 중에는 1시간에 한 번 원격을 본다. Stop에서는 보지 않는다


def auto_update_on() -> bool:
    return read_json(UPDATE_CFG, {}).get("auto", True)


def self_update(timeout: float) -> tuple[str, str]:
    """도구 저장소를 원격으로 fast-forward한다. 이 컴퓨터에서 고친 파일이나 push 안 한 커밋이 있으면 받지 않는다.
    (updated, 받은 커밋 oneline) 또는 (skipped, 이유)."""
    repo = SELF_REPO
    if not (repo / ".git").exists() or not has_upstream(repo):
        return "skipped", "git 클론이 아니거나 추적하는 원격 브랜치가 없음"
    if dirty(repo):
        return "skipped", "이 컴퓨터에서 고친 파일이 있음"
    err = fetch(repo, timeout)
    if err:
        return "skipped", f"fetch 실패 ({err})"
    ahead, behind = counts(repo)
    if ahead:
        return "skipped", f"push 안 한 커밋 {ahead}개가 있음"
    if not behind:
        return "skipped", "최신"
    log = git(repo, "log", "--oneline", "--reverse", "HEAD..@{u}").stdout.strip()
    r = git(repo, "merge", "-q", "--ff-only", "@{u}")
    if r.returncode:
        return "skipped", f"갱신 실패 ({first_line(r.stderr)})"
    return "updated", log


def updated_line(log: str) -> str:
    subjects = [line.split(" ", 1)[-1] for line in log.splitlines()]
    more = f" 외 {len(subjects) - 3}개" if len(subjects) > 3 else ""
    return f"도구 갱신 ({len(subjects)}개 커밋): " + "; ".join(subjects[:3]) + more


def auto_update(direction: str) -> str | None:
    """훅에서 도구를 갱신한다. 받았을 때만 한 줄을 남기고, 못 받은 이유는 조용히 넘긴다(다음 훅에서 다시 본다)."""
    every = SELF_UPDATE_EVERY.get(direction)
    if every is None or not auto_update_on() or not (SELF_REPO / ".git").exists():
        return None
    try:
        if time.time() - float(stamp(SELF_REPO).read_text(encoding="utf-8")) < every:
            return None
    except (OSError, ValueError):
        pass
    try:
        state, info = self_update(timeout=8 if direction == "pull" else 5)
    except subprocess.TimeoutExpired:
        return None
    return updated_line(info) if state == "updated" else None


def cmd_update(args) -> int:
    if args.enable or args.disable:
        write_json(UPDATE_CFG, {**read_json(UPDATE_CFG, {}), "auto": bool(args.enable)})
        print("자동 갱신 " + ("켬 (세션 시작마다, 대화 중 1시간마다)" if args.enable else "끔. brain update로 직접 받는다"))
        return 0
    if args.check:
        if not (SELF_REPO / ".git").exists() or not has_upstream(SELF_REPO):
            print("git 클론이 아니거나 추적하는 원격 브랜치가 없음")
            return 1
        err = fetch(SELF_REPO)
        if err:
            print(f"fetch 실패 ({err})")
            return 1
        log = git(SELF_REPO, "log", "--oneline", "--reverse", "HEAD..@{u}").stdout.strip()
        print("받을 변경:\n" + log if log else "최신입니다")
    else:
        state, info = self_update(timeout=20)
        print(updated_line(info) if state == "updated" else ("최신입니다" if info == "최신" else f"갱신하지 않음: {info}"))
        if state != "updated" and info != "최신":
            return 1
    print("자동 갱신: " + ("켬" if auto_update_on() else "끔"))
    return 0


def cmd_setup(args) -> int:
    log = lambda m: print(f"[setup] {m}")
    for tool in ("git", "uv"):
        if not shutil.which(tool):
            log(f"{tool}가 없습니다. 설치 후 다시 실행하세요")
            return 1
    ensure_vaults(log)
    ensure_skill(log)
    ensure_hooks(log)
    if not shutil.which("rg"):
        log("rg(ripgrep)가 없으면 grep으로도 되지만 설치를 권장 (Windows: winget install BurntSushi.ripgrep.MSVC)")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔 cp949 대비
    ap = argparse.ArgumentParser(prog="brain")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("sync", help="훅이 부르는 동기화")
    s.add_argument("direction", choices=list(POLICIES))
    s.set_defaults(func=cmd_sync)
    s = sub.add_parser("vault", help="vault 목록과 추가")
    s.add_argument("action", choices=["list", "add"])
    s.add_argument("name", nargs="?")
    s.add_argument("remote", nargs="?")
    s.add_argument("path", nargs="?")
    s.set_defaults(func=cmd_vault)
    s = sub.add_parser("search", help="초성 검색")
    s.add_argument("query", nargs="+")
    s.set_defaults(func=cmd_search)
    s = sub.add_parser("visualize", aliases=["visual"], help="그래프 HTML을 만들어 브라우저로 연다")
    s.add_argument("--vault")
    s.add_argument("--out")
    s.add_argument("--no-open", action="store_true")
    s.add_argument("--no-voice", action="store_true", help="안내 음성을 넣지 않는다")
    s.set_defaults(func=cmd_visualize)
    sub.add_parser("index", help="INDEX.md 다시 생성").set_defaults(func=cmd_index)
    sub.add_parser("lint", help="노트 형식, 깨진 링크, 미해결 충돌 검사").set_defaults(func=cmd_lint)
    sub.add_parser("conflicts", help="미해결 충돌 목록").set_defaults(func=cmd_conflicts)
    sub.add_parser("setup", help="vault clone, 스킬 연결, 훅 등록").set_defaults(func=cmd_setup)
    s = sub.add_parser("review", help="후보 제안: 대기 후보 JSON, --auto-merge, --scan, --done/--reject <id...>")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--auto-merge", "--suggestion-merge", dest="auto_merge", action="store_true",
                   help="제안대로 기록할 후보 JSON. 후보마다 auto 또는 hold(묻는 까닭)")
    g.add_argument("--scan", action="store_true", help="머지된 docs 변경과 조용해진 대화에서 후보를 만든다")
    g.add_argument("--done", nargs="+", metavar="ID", help="기록한 후보")
    g.add_argument("--reject", nargs="+", metavar="ID", help="거절한 후보. 다시 띄우지 않는다")
    g.add_argument("--enable", action="store_true")
    g.add_argument("--disable", action="store_true")
    g.add_argument("--auto", action="store_true", help="훅이 띄운 후보를 Claude가 판단해 바로 처리 (기본)")
    g.add_argument("--ask", action="store_true", help="훅이 띄운 후보를 표로 보여 주고 묻기")
    s.set_defaults(func=cmd_review)
    s = sub.add_parser("repo", help="repo 이름(owner/name)과 이 컴퓨터의 클론: list, set <owner/name> <경로>, migrate [--write]")
    s.add_argument("action", choices=["list", "set", "migrate"])
    s.add_argument("slug", nargs="?")
    s.add_argument("path", nargs="?")
    s.add_argument("--write", action="store_true", help="migrate: 목록만 보이지 않고 노트를 고친다")
    s.set_defaults(func=cmd_repo)
    s = sub.add_parser("update", help="도구를 지금 갱신. --check는 받을 커밋만, --enable/--disable은 자동 갱신")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="받을 커밋만 보여 준다")
    g.add_argument("--enable", action="store_true", help="자동 갱신 켜기 (기본)")
    g.add_argument("--disable", action="store_true", help="자동 갱신 끄기")
    s.set_defaults(func=cmd_update)
    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return 0
    if args.cmd == "vault" and args.action == "add" and not (args.name and args.remote):
        ap.error("brain vault add <이름> <원격 주소> [경로]")
    if args.cmd == "repo" and args.action == "set" and not (args.slug and args.path):
        ap.error("brain repo set <owner/name> <클론 경로>")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
