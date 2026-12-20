# brain-cli

Claude Code에서 쓰는 마크다운 지식 저장소 도구입니다. 지식은 vault(git 저장소)마다 나눠 두고, 이 도구 하나로 찾고, 기록하고, 동기화하고, 그래프로 봅니다.

- 검색 엔진이 없습니다. Claude가 vault마다 자동 생성되는 `INDEX.md` 목차를 읽고 `rg`로 찾습니다. 노트가 많아 목차가 커지면 2단 목차로 나눕니다(아래 "2단 목차")
- 동기화는 git과 Claude Code 훅입니다. 서버가 없습니다
- vault는 몇 개든 둡니다(개인, 회사, 가족). vault마다 원격 저장소가 따로 있어서 회사 저장소에는 회사 노트만 올라갑니다
- 여럿이 같은 vault를 쓰면 충돌을 자동으로 정리하고, 사람이 봐야 하는 충돌만 표시해 Teams로 알립니다
- 머지된 docs 변경과 끝난 대화에서 남길 후보를 만들고, Claude가 기록할지 거절할지 정해 처리합니다. 매번 확인받으려면 `review --ask`

## 설치

필요한 것: git, [uv](https://docs.astral.sh/uv/), (권장) ripgrep. Windows는 Git Bash에서 실행합니다.

```sh
git clone https://github.com/nobel6018/brain-cli.git ~/brain-cli
uv run --script ~/brain-cli/brain.py vault add work https://github.com/your-org/brain.git ~/work/brain
uv run --script ~/brain-cli/brain.py setup
```

`setup`이 하는 일:
- `~/.config/brain/vaults.json`에 등록된 vault 중 없는 것을 clone
- 스킬을 `~/.claude/skills/brain`에 연결 (Windows는 디렉터리 정션)
- `~/.claude/settings.json`에 훅 3개 추가 (백업 `settings.json.bak-brain`)
- 팀 vault의 git 이메일로 Teams 멘션이 되는지 검사

## 명령

| 명령 | 하는 일 |
|---|---|
| `vault list`, `vault add <이름> <원격> [경로]` | vault 목록, 추가(clone, `.brain/config.json` 틀 생성) |
| `sync pull\|push\|fresh` | 훅이 부르는 동기화 |
| `index` | INDEX.md(2단 목차면 `.brain/index/`도) 다시 생성 |
| `search <초성>` | 초성 검색(`ㄱㅎㅇ`, `박ㅅ`). 일반 키워드는 rg |
| `lint` | 형식, 깨진 링크, 미해결 충돌, 번복 표시, 낡은 Source 요약, 공유 vault 노트의 로컬 경로 |
| `conflicts` | 미해결 충돌 목록 |
| `visualize [--vault 이름]` (별칭 `visual`) | 노트 우주 HTML을 만들어 브라우저로 엶. 별을 누르면 본문 |
| `review [--auto-merge\|--scan\|--done <id...>\|--reject <id...>\|--enable\|--disable\|--auto\|--ask]` | 후보 제안. `--auto`(기본)와 `--ask`는 훅이 띄운 후보를 Claude가 판단해 처리할지, 표로 물을지 정한다. 인자 없이는 대기 후보 JSON. `--auto-merge`(별칭 `--suggestion-merge`)는 후보마다 제안대로 기록할지(`auto`), 물어야 할 까닭(`hold`: vault 미정, 백링크가 있는 노트 삭제)을 붙인다 |
| `repo list`, `repo set <owner/name> <경로>`, `repo migrate [--write]` | Source 노트가 가리키는 repo와 이 컴퓨터의 클론 위치, 직접 지정, 옛 경로 형식을 이름으로 바꾸기 |
| `update [--check\|--enable\|--disable]` | 이 도구를 지금 갱신. `--check`는 받을 커밋만 보여 줌, `--enable`/`--disable`은 자동 갱신 켜고 끄기 |

인자 없이 `brain`만 치면 이 목록을 보여 줍니다.


## 2단 목차

질문마다 목차 전체를 읽으므로 목차가 약 8k토큰을 넘으면 lint가 알립니다. vault 설정 `.brain/config.json`에 주제를 적으면 목차가 둘로 나뉩니다.

```json
"index": {
  "topics": [
    {"name": "api", "desc": "API 서버", "match": "api|server|서버"},
    {"name": "web", "desc": "웹 화면", "match": "web|frontend|화면"}
  ],
  "split_by_type_tokens": 4000
}
```

- `INDEX.md`에는 주제 표(주제, 노트 수, 범위, 하위 목차 경로)와 Project 목록만 둡니다. 주제별 목록은 `.brain/index/<주제>.md`에 둡니다
- 노트의 주제는 frontmatter `topic`이 주제 이름이면 그것, 아니면 `match` 정규식이 처음 맞는 주제입니다. 파일 이름과 `repo`를 먼저 보고, 다음에 제목과 aliases를 봅니다. 어디에도 안 맞으면 "기타"입니다
- 주제 목록이 `split_by_type_tokens`(기본 4000)를 넘으면 type별로 한 번 더 나눕니다(`<주제>-decisions.md` 등)
- `.brain/`은 노트로 읽지 않아서 옛 도구도 하위 목차를 건너뜁니다. 동기화 충돌이 나면 INDEX.md처럼 다시 만듭니다
- lint는 8k토큰을 넘는 하위 목차, 설정에 없는 `topic`, 기타가 10%를 넘을 때 경고합니다

## vault 설정 `.brain/config.json`

```json
{
  "name": "work",
  "title": "회사",
  "scope": "회사 제품, 고객사, 회사 결정",
  "shared": true,
  "email_domain": "example.com",
  "members": {"me@personal.example": {"upn": "me@example.com", "name": "홍길동"}},
  "teams": {"webhook": ""}
}
```

- `scope`: 기록할 때 Claude가 어느 vault에 넣을지 고르는 기준
- `shared`: 여럿이 같이 쓰는 vault(회사 팀, 가족 등). 충돌 알림을 보내고, 다른 vault 노트로 링크하면 lint 오류(동료에게는 깨진 링크이고 제목이 드러남)
- `members`, `email_domain`: git 이메일을 Teams 계정(UPN)으로 바꾸는 표
- `teams.webhook`: Teams Workflows의 "웹훅 요청을 받으면 채널에 게시" 흐름 URL. vault마다 다른 채널로 보낼 수 있음

## repo 가리키기

Source 노트의 `repo`는 원격 이름 `owner/name`(예: `example-org/api`)입니다. 로컬 경로는 컴퓨터마다 달라서, 동료가 다른 폴더에 클론하면 낡음 검사와 머지 감지가 그 repo를 건너뜁니다.

- 클론 위치는 컴퓨터마다 `~/.config/brain/repos.json`에 둡니다. 없거나, 그 경로가 사라졌거나, origin이 다르면 다시 찾습니다
- 찾는 곳은 등록된 vault의 부모 폴더, 캐시에 있는 repo의 부모 폴더, 홈 아래 두 단계(`~/*`, `~/*/*`)입니다. origin 주소(https, ssh, `.git` 유무와 상관없이)의 `owner/name`이 같은 클론을 씁니다
- 찾기는 `lint`, `review --scan`, `repo` 명령만 합니다. 훅(`sync`)은 찾지 않고 `visualize`는 캐시만 봅니다. 실측(2026-11-30, 클론 39개가 있는 홈)으로 한 번 훑는 데 약 0.4초이고, 대부분은 클론마다 도는 `git config` 한 번입니다
- 이 컴퓨터에 없는 repo는 조용히 건너뜁니다. 못 찾은 이름은 같은 실행 안에서 다시 찾지 않고 다음 실행에서 다시 찾습니다
- 찾는 곳 밖에 클론했으면 `brain repo set example-org/api ~/code/deep/api`로 지정합니다. 그 클론의 origin이 다르면 거절합니다
- 옛 형식(`~/...`, 절대경로, 홈 기준 상대경로)도 읽습니다. `brain repo migrate`는 바꿀 목록만 보여 주고, `--write`를 붙이면 각 클론의 origin 이름으로 바꿉니다. origin이 없거나 이 컴퓨터에 클론이 없는 노트는 그대로 둡니다. 고친 노트는 다음 Stop 훅이 커밋하고 올립니다
- 공유 vault 노트의 본문이나 frontmatter에 홈 경로(`~/`, `/Users/<이름>/`, `/home/<이름>/`, `C:\Users\`)가 있으면 lint가 경고합니다. 다른 repo의 파일은 `example-org/api`의 `docs/a.md`처럼 repo 이름과 repo 안 경로로 씁니다. 코드 블록 안은 보지 않고, 개인 vault는 경고하지 않습니다

## 동기화 시점

| 훅 | 동작 |
|---|---|
| SessionStart | 로컬 변경 커밋, 받기, 합치기, 올리기. 도구 갱신. 미해결 충돌과, 조건이 찬 대기 후보를 Claude에게 알림 |
| UserPromptSubmit | 마지막 확인 뒤 5분이 지났고 작업 트리가 깨끗할 때만 fast-forward로 받기. 도구는 1시간에 한 번 갱신. 조건이 찬 대기 후보를 알림 |
| Stop | 바뀐 게 있으면 목차 갱신, 커밋, 합치기, 올리기. 없으면 네트워크를 쓰지 않음 |

push가 거절되면(동시에 올림) 다시 받아 합치고 3번까지 올립니다.

## 후보 제안

남길 것을 사용자가 "남겨줘"라고 할 때까지 기다리지 않고, 결론이 굳은 신호가 오면 후보를 만들어 알립니다. 기본으로 켜져 있습니다.

| 신호 | 읽는 것 | 후보 |
|---|---|---|
| 머지 | `origin: repo` Source 노트가 가리키는 repo. `git fetch` 뒤 원격 기본 브랜치(`origin/HEAD`)와 비교하므로 로컬에서 pull하지 않아도 잡습니다 | 갱신(문서가 바뀜), 옮김, 삭제, 새 문서(마지막으로 연결한 뒤 `docs/`에 생긴 문서). 커밋 제목의 `(#123)`으로 PR 번호를 붙입니다 |
| 조용해진 대화 | `~/.claude/projects/*/*.jsonl` 중 30분 동안 바뀌지 않은 기록. 사용자와 Claude의 글만 읽고 도구 입력과 결과, subagent 기록은 읽지 않습니다 | 결정, 사실. 대화 중에 바뀐 결정은 마지막 결론만 띄우고 바뀌기 전 결론을 한 줄 붙입니다 |

- 훅은 캐시만 읽고, 조건이 찼을 때만 Claude에게 후보를 보여 주라고 알립니다. Claude는 사용자 요청을 먼저 끝낸 뒤 답변 끝에 후보를 처리합니다. 기본(`auto`)은 Claude가 후보마다 기록과 거절을 정해 바로 처리하고 결과만 알립니다. 일회성 사건과 이미 CLAUDE.md, 메모리, 문서에 있는 내용은 거절합니다. vault가 정해지지 않은 후보, 다른 노트가 링크하는 노트의 삭제, vault를 확신할 수 없는 후보만 묻습니다. `brain review --ask`로 바꾸면 개발 후보 중 갱신과 옮김만 바로 기록하고 나머지는 표로 묻습니다. `/brain review`를 직접 부르지 않아도 됩니다
- 띄우는 조건: 후보가 5개 이상 쌓였거나, 가장 오래된 후보가 4시간 기다렸을 때. 한 번 띄우면 4시간 동안은 어느 세션에도 다시 띄우지 않습니다(그 사이 5개가 더 쌓이면 띄움). `review.json`의 `surface_count`, `surface_age_hours`, `surface_gap_hours`로 바꿉니다
- fetch와 초안은 5분에 한 번 분리된 `review --scan` 프로세스가 합니다. 훅 시간이 늘지 않습니다
- 초안은 `claude -p --model haiku --safe-mode --no-session-persistence --tools ""` 입니다. 훅, 플러그인, CLAUDE.md 없이 돌고 대화 기록을 남기지 않습니다. 한 번에 기록 5개까지, 세션이 이어지면 새로 붙은 부분과 지난 후보만 다시 넣습니다
- 처음 돈 시각(`~/.config/brain/review.json`의 `since`) 뒤의 대화만 읽습니다. 켜자마자 옛 기록을 한꺼번에 읽지 않습니다
- 후보는 vault 밖 `~/.cache/brain/candidates/`에 둡니다. 확인 전 후보에는 어느 vault에도 넣으면 안 될 내용이 섞일 수 있어서입니다. 거절한 후보는 여기에 기록해 다시 띄우지 않습니다. 초안 호출마다 토큰과 비용이 `drafts.jsonl`에 남습니다
- `/brain review --auto-merge`는 그 한 번만 묻지 않고 제안대로 기록합니다. vault가 정해지지 않은 후보와, 다른 노트가 링크하는 노트를 지우는 후보만 묻습니다. 공유 vault에 한 번 push한 내용은 git 기록에 남으니 대화 후보가 많을 때는 기록 목록을 훑어봅니다
- 끄기: `brain review --disable`. `review.json`에서 `quiet_minutes`(30), `drafts_per_scan`(5), `model`(haiku)을 바꿀 수 있습니다

비용 실측(2026-11-29, Haiku). 금액은 `claude -p`가 알려 준 목록 가격 기준이고, 구독으로 로그인했다면 돈 대신 사용량 한도에서 빠집니다.

| 대상 | 초안 호출 | 입력 토큰 | 출력 토큰 | 금액 |
|---|---|---|---|---|
| 하루(그날 마지막으로 바뀐 기록 7개, 처음부터 끝까지) | 7 | 42,300 | 5,563 | $0.0093 |
| 다른 날 조용해진 기록 4개 | 4 | 37,921 | 9,391 | $0.0112 |

호출마다 프롬프트와 출력 형식으로 약 4,300토큰이 고정으로 들고, 나머지는 대화 글 길이에 비례합니다. 기록 하나에서 읽는 글은 6만 자(약 4만 토큰)까지입니다. 실제 사용량은 `~/.cache/brain/candidates/drafts.jsonl`에서 봅니다.

## 충돌 처리

| 충돌 | 처리 |
|---|---|
| INDEX.md, `.brain/index/` | 다시 생성 |
| frontmatter 목록(aliases 등) | 합집합 |
| frontmatter 값 | 먼저 올린 값을 두고 `[!conflict]` 블록에 양쪽 값 |
| 본문, 겹치지 않는 줄 | 자동으로 합침 |
| 본문, 같은 줄 | 양쪽을 `[!conflict]` 블록으로 남겨 올림 |
| 한쪽 삭제, 한쪽 수정 | 수정본 유지 |

`[!conflict]` 블록이 있으면 lint 오류가 나고, 다음 세션에서 Claude가 합친 안을 보여 주고 확인받아 정리합니다. 팀 vault면 push한 쪽이 노트 owner, 직전 작성자, 자신을 Teams로 멘션합니다.

## 그래프

`visualize`는 vault를 3D 우주로 그립니다. 노트는 별(색은 타입, 크기는 연결 수, 밝기는 마지막 활동일), 링크는 빛의 줄기, 링크로 묶인 주제는 성운입니다. 별을 누르면 카메라가 그 별로 날아가고 패널에 본문과 백링크가 열립니다. 본문의 [[링크]]와 백링크를 누르면 그 별로 갑니다. 검색은 초성(`ㄴㄱ`)도 되고, `주제 | 타입`으로 성운 묶음을, `7일 | 2주 | 30일 | 전체`로 기간을 고릅니다. 주소의 `#select=<id>`, `#view=type`으로 그 화면을 바로 엽니다. WASD나 방향키로 화면을 옮기고(Shift는 빠르게), 빈 곳 더블클릭이나 ESC는 전체 보기로 돌아갑니다. 별은 성운보다 훨씬 밝은 점광원이라 화면에서 하얗게 빛나고, 성운은 실처럼 빛나는 가스와 빛을 먹는 먼지 띠로 그려 별이 그 사이로 드러납니다. WebGL2가 필요합니다.

배경에는 용골자리 성운 사진(ESO/T. Preibisch, CC BY 4.0)을 어둡게 깔고, 노트 성운이 진한 곳과 별을 고른 동안에는 더 어둡게 해 노트가 묻히지 않게 합니다. 사진을 받지 못하면 배경 없이 그립니다.

안내 음성은 빌드할 때 로컬 음성 모델(Qwen3-TTS 1.7B, 오픈 가중치)로 녹음해 HTML에 넣습니다. 목소리는 같은 계열 모델에 "차분하고 정중한 30대 후반 남성 바리톤"이라는 설명만 주고 새로 만든 것(`voice/ref.wav`)이라 실제 사람의 목소리가 아닙니다. 화면에 이미 보이는 숫자는 읽지 않습니다. 처음 누르면 이번 주 작업이 몰린 곳, 2주 넘게 그대로인데 이어진 노트가 바뀐 노트, 미해결 충돌과 확인을 기다리는 후보를 브리핑합니다. 별을 열면 주의할 신호(충돌, 원본 문서 변경, 대체된 결정, 가리키는 노트가 2주 넘게 나중에 바뀜)가 있는 노트만 그 신호를 말하고, 같은 문장을 패널에 근거 노트 링크와 함께 보여 줍니다. 노트 내용은 밖으로 나가지 않습니다. 처음 한 번 모델 약 4.5GB를 받고, Apple 실리콘에서 대사 40여 개를 2~3분에 녹음하며, 이후에는 바뀐 대사만 다시 녹음합니다(`~/.cache/brain/voice`). 화면 오른쪽 아래 `소리 켜짐` 단추로 끄고(브라우저가 기억합니다), `--no-voice`로 빌드하면 음성 없이 바로 엽니다.

three.js, marked, DOMPurify, Pretendard 글꼴을 처음 한 번 jsDelivr에서 받아 캐시(`~/.cache/brain/vendor`, Windows는 `%LOCALAPPDATA%\brain\vendor`)에 둡니다. 버전과 SHA-256이 코드에 고정돼 있어 다른 파일은 쓰지 않습니다. 그 뒤로는 오프라인에서도 열립니다. HTML은 임시 폴더에 매번 새로 만들고 글꼴은 통째로 넣습니다(약 2.7MB). 쓰인 글자만 남기는 부분 집합은 만들 때마다 2.5초가 더 들고 검색창에 새로 친 글자가 다른 글꼴로 보여서 쓰지 않습니다.

## 업데이트

도구는 스스로 갱신합니다. SessionStart 훅마다, 대화 중에는 1시간에 한 번 원격을 보고 새 커밋이 있으면 fast-forward로 받습니다. 받으면 `[brain] 도구 갱신 (N개 커밋): ...` 한 줄이 뜹니다. 바로 받으려면 `brain update`.

- 이 컴퓨터에서 도구를 고치고 있으면(고친 파일이나 push 안 한 커밋) 받지 않습니다. 개발 중인 작업을 덮지 않습니다
- 스킬(`skill/brain`)도 이 저장소에 있어서 같이 갱신됩니다
- 주의: 이 저장소에 push된 코드는 다음 세션에 모든 사용자 컴퓨터에서 바로 실행됩니다. 받기 전에 직접 보려면 `brain update --disable`로 끄고 `brain update --check`, `brain update`로 받습니다

## 라이선스

MIT
