---
name: brain
description: 여러 vault(개인, 회사, 가족 등)로 나뉜 마크다운 지식 저장소를 찾고 기록한다. "브레인에서 찾아줘", "예전에 뭐라고 결정했지", "이거 브레인에 남겨줘", "결정 기록해줘", repo 문서를 브레인에 연결해 달라는 요청, 브레인 그래프를 보여 달라는 요청, 훅이 알린 브레인 후보 확인(/brain review)에 쓴다. 프로젝트 맥락이 필요한 작업을 시작할 때 먼저 찾아보는 데도 쓴다. 도구 갱신(/brain update)에도 쓴다. 인자: ask, capture, ingest, review, resolve, lint, visualize, update, help.
---

# brain

지식은 vault별 git 저장소의 마크다운에 있다. 검색 엔진은 없다. 목차(INDEX.md)와 grep으로 찾는다. 동기화는 훅이 한다.

CLI: `uv run --quiet --script "$(realpath ~/.claude/skills/brain)/../../brain.py" <명령>` (아래에서 `brain`). 링크를 먼저 풀어야 한다. Windows는 정션 뒤의 `..`를 글자 그대로 처리해 `~/.claude/brain.py`를 찾는다.

먼저 `brain vault list`로 이 컴퓨터의 vault 이름, 경로, 담는 범위(scope)를 확인한다.

## 명령 목록

`/brain`을 인자 없이 부르거나 `/brain help`면 vault 목록 한 줄과 함께 아래 표를 그대로 보여 주고, 무엇을 할지 묻는다. 대기 후보가 있으면(`brain review`의 후보 수) 표 아래에 "후보 N개 대기 중, /brain review" 한 줄을 붙인다.

| 명령 | 하는 일 |
|---|---|
| `/brain <질문>` 또는 `/brain ask <질문>` | 브레인에서 찾아 근거 노트와 함께 답 |
| `/brain capture <내용>` | 결정, 사실을 노트로 기록 (표로 보여 주고 확인받은 뒤) |
| `/brain ingest <repo>` | repo의 docs와 README를 Source 노트로 연결 |
| `/brain review` | 쌓인 후보를 표로 보고 골라서 기록 |
| `/brain review --auto-merge` (`--suggestion-merge`) | 묻지 않고 제안대로 기록. vault가 정해지지 않은 후보와 백링크가 있는 노트 삭제만 묻는다 |
| `brain review --ask` / `--auto` | 훅이 띄운 후보를 표로 묻기 / Claude가 판단해 처리(기본) |
| `/brain resolve` | 동기화 충돌 정리 |
| `/brain lint` | 노트 형식, 깨진 링크, 충돌 검사 |
| `/brain visualize` (`visual`) | 노트 그래프를 3D로 열기. 뒤에 vault 이름을 주면 그 vault만 |
| `/brain update` | 도구 지금 갱신 (평소엔 자동) |
| `/brain help` | 이 목록 |

인자가 표의 명령이 아니면 ask로 본다. 단 `visual`은 visualize로 본다. `/brain review --review`처럼 명령 뒤 인자가 그 명령에 없는 옵션이면 ask로 넘기지 말고 그 명령의 사용법을 한 줄로 보여 준다.

## ask: 찾기

1. 관련 vault의 `INDEX.md`를 읽는다. 맨 위에 "## 주제" 표가 있으면 2단 목차다. 질문에 맞는 하위 목차(`.brain/index/...`) 1~2개만 골라 읽는다. 한 줄 요약(description)이 답이면 노트를 열지 않고 답한다
2. 목차로 안 되면 `rg -i -l "<키워드>" <vault 경로들> --glob '!INDEX.md'`. 안 나오면 동의어, 영어 표현, 도구 이름으로 바꿔 다시 찾는다
3. 초성 질의는 `brain search ㄱㅎㅇ`
4. 노트는 필요한 절(## 결정, ## 현재 상태 등)만 읽는다. 답에 근거 노트 경로를 붙인다
5. 번복된 결정은 목차에 없다. 노트에서 `superseded_by`를 만나면 따라가 최신 결정으로 답한다

## capture: 기록

1. 남길 후보를 표로 보여 주고 확인받기 전에는 쓰지 않는다

   | type | 제목 | vault | description(목차 한 줄) |
   |---|---|---|---|

   vault는 각 vault의 scope로 고른다. 애매하면 `?`를 붙여 묻는다. 한 번 push한 내용은 다른 vault로 옮겨도 git 기록에 남으므로, 팀 vault에 개인 내용이 들어가지 않게 여기서 막는다
2. 같은 대상이 있는지 INDEX.md와 rg로 먼저 확인한다. 있으면 그 노트를 고친다
3. 관련 노트 링크를 1~2개 제안한다(그래프가 이 링크로 이어진다). 팀 vault 노트는 같은 vault 노트만 링크한다
4. 아래 "노트 형식"대로 쓰고 `brain lint`로 오류 0을 확인한다. 커밋, push, INDEX.md는 훅이 한다

## ingest: repo 문서 연결

1. 대상 repo의 `docs/`와 README를 읽는다
2. 문서마다 `sources/<repo>--<문서>.md` Source 노트: `origin: repo`, `repo`(원격 이름 `owner/name`, `git -C <클론> config --get remote.origin.url`에서. 예: `example-org/api`), `path`, `commit`(`git rev-parse --short HEAD`), 요약 3~5줄. 원본을 복사하지 않는다
   - 로컬 경로(`~/...`)는 쓰지 않는다. 동료 컴퓨터에서는 클론 위치가 다르다. 각 컴퓨터의 brain이 이름으로 클론을 찾는다
   - 본문에서 다른 repo의 파일을 가리킬 때도 repo 이름과 repo 안 경로로 쓴다(`example-org/api`의 `docs/a.md`). 공유 vault에서 홈 경로를 쓰면 lint가 경고한다
   - 클론을 못 찾으면 `brain repo list`로 보고, 찾는 곳 밖의 클론은 `brain repo set <owner/name> <경로>`로 지정한다
3. 문서에서 나온 Project, Concept, Decision 후보는 capture 절차로 확인받는다

## review: 자동 처리 (기본)

훅이 `[brain] 브레인 후보 N개 대기 (...). ... review 자동 처리 절차로 ...`를 띄우면 이 절차를 따른다. 사용자 요청을 먼저 끝내고 같은 답변 끝에 처리한다. 사용자에게 후보 표를 보여 주거나 "추천대로?"라고 묻지 않는다. 기록할지 거절할지는 Claude가 정한다.

1. `brain review --auto-merge`로 후보 JSON을 받는다. `errors`가 있으면 한 줄로 알린다
2. 후보마다 기록, 거절, 묻기 중 하나로 정한다
   - 거절: 일회성 사건(PR 머지, 배포 한 번), 이미 CLAUDE.md, 메모리, 설정 파일, repo 문서에 같은 내용이 있는 것, 다른 대화에서 다시 찾을 일이 없는 것
   - 기록: 나머지. 같은 대상의 노트가 vault에 있으면(INDEX.md와 rg로 확인) 새로 만들지 않고 그 노트를 고친다
   - vault 판단: 제안된 vault가 내용과 맞지 않으면(회사 내용이 개인 vault로, 재무가 회사 공용 vault로 가는 등) 맞는 vault로 옮겨 쓴다. 맞는 vault가 어디인지 확신이 서지 않을 때만 묻기로 둔다
   - 묻기: `hold`가 붙은 후보(vault 미정, 백링크가 있는 노트 삭제)와 위 vault 판단에서 확신이 서지 않은 후보만
3. 기록할 후보를 아래 "후보 확인" 5번 방법대로 쓰고 `brain review --done <id...>`, 거절한 후보는 `brain review --reject <id...>`로 닫는다. 후보가 많으면 쓰기를 하위 에이전트 하나에 맡겨도 된다
4. `brain lint`로 오류 0을 확인한다
5. 답변 끝 "브레인 후보" 절에 결과를 짧게 적는다. 기록은 vault별로 제목을 쉼표로 묶어 한 줄, 거절은 "거절: <제목> (까닭)"을 한 줄로 묶는다. 묻기로 둔 후보가 있을 때만 그 후보를 표로 보여 주고 묻는다

사용자가 기록이나 거절을 되돌려 달라고 하면 그 노트를 고치거나 지운다. 매번 묻는 방식으로 돌리려면 `brain review --ask`.

## review: 후보 확인

훅이 `--ask` 설정에서 `[brain] 브레인 후보 N개 대기 (...). ... review 절차로 후보를 처리한다 (Source 노트 갱신과 옮김은 바로 기록, 나머지는 표로 묻기)`를 띄웠거나 사용자가 /brain review를 부르면 이 절차를 따른다. 훅이 띄운 경우에는 사용자 요청을 먼저 끝내고 같은 답변 끝에 "브레인 후보" 절로 짧게 붙인다. 하던 작업을 멈추고 묻지 않는다. 훅은 후보가 쌓였거나 오래 기다렸을 때만 띄우므로 사용자가 /brain review를 기억할 필요가 없다. 후보는 원격 기본 브랜치에 머지된 docs 변경(개발)과 30분 동안 조용해진 대화(대화)에서 자동으로 만든 초안이다.

후보는 위험도로 나눠 다룬다.

| 후보 | 처리 | 이유 |
|---|---|---|
| 개발 후보 중 갱신, 옮김 | 묻지 않고 바로 쓰고, 쓴 목록만 알린다 | 이미 있는 Source 노트를 고치는 일이고, 원문이 repo에 머지돼 있어 새로 드러나는 정보가 없다 |
| 개발 후보 중 새 문서 | 묻는다 | vault는 그 repo의 Source 노트가 가장 많은 vault로 추정한 값이라 틀릴 수 있다 |
| 개발 후보 중 삭제 | 묻는다 | 노트를 지우면 링크가 깨진다 |
| 대화 후보(결정, 사실) | 묻는다 | 대화에는 다른 vault에 넣어야 할 내용이 섞이고, 공유 vault에 한 번 push하면 git 기록에 남는다 |

묻는 후보는 확인받기 전에 아무것도 쓰지 않는다.

1. `brain review`로 대기 후보 JSON을 받는다. `errors`가 있으면 한 줄로 알린다
2. 바로 쓰는 개발 후보(갱신, 옮김)를 5번 방법대로 먼저 쓰고 `--done`으로 닫는다
3. 남은 후보마다 같은 대상이 vault에 있는지 INDEX.md와 rg로 확인해 행마다 "새로" 또는 "고침: <노트>"를 붙인다
4. vault별 표로 보여 준다. 바로 쓴 후보는 표 위에 "바로 기록: <제목> (<vault>)" 한 줄씩만 적는다

   | # | 종류 | 제목 | vault | description | 출처 | 새로/고침 |
   |---|---|---|---|---|---|---|

   표 아래에 답하는 법을 한 줄로 적는다: "전부 기록은 '응', 일부는 번호(1 3), 빼려면 '2 빼고', 다시 띄우지 않으려면 '2 거절'". 종류는 `label`(갱신, 옮김, 삭제, 새 문서, 결정, 사실). 출처는 개발 후보면 `repo`의 `path`와 `prs`, 대화 후보면 `started`와 `first` 앞부분. `before`가 있으면 그 행 아래에 "바뀌기 전: <before>" 한 줄을 붙인다. vault가 `?`이면 scope로 제안하고 묻는다. 대화 후보의 근거가 더 필요하면 `transcript`에서 `quote`를 rg로 찾아 앞뒤를 읽는다
5. 바로 쓰는 후보와 확인받은 후보만 이렇게 쓴다
   - 갱신: `git -C <repo> show <ref>:<path>`로 원격 문서를 읽고 Source 노트(`note`)의 요약과 `commit`(후보의 `commit`)을 고친다
   - 옮김: `path`를 `new_path`로 바꾸고 같은 방법으로 요약과 commit을 고친다. 삭제: 노트를 지울지 묻는다
   - 새 문서: ingest 절차로 Source 노트를 만든다
   - 결정, 사실: capture 절차와 노트 형식대로 쓴다
6. 쓴 후보는 `brain review --done <id...>`, 거절한 후보는 `brain review --reject <id...>`. 거절한 후보는 다시 뜨지 않는다. 답을 받지 못한 후보는 그대로 둔다
7. `brain lint`로 오류 0을 확인한다

### --auto-merge: 제안대로 기록

사용자가 `/brain review --auto-merge`(별칭 `--suggestion-merge`)를 부르면 그 한 번은 묻지 않고 제안대로 기록한다. 사용자가 위험을 알고 고른 것이므로 다시 확인하지 않는다.

1. `brain review --auto-merge`로 후보 JSON을 받는다. 후보마다 `auto: true` 또는 `hold`(묻는 까닭)가 붙어 있다
2. `auto` 후보는 위 5번 방법대로 바로 쓴다. 삭제 후보는 노트를 지운다(같이 지우는 노트끼리의 링크만 있으면 `auto`다). 같은 대상이 vault에 있으면 새로 만들지 않고 그 노트를 고친다
3. 쓴 후보를 `brain review --done <id...>`로 닫고 `brain lint`로 오류 0을 확인한다
4. 쓴 목록을 vault별로 한 줄씩("기록: <제목> (<vault>)") 알린다
5. `hold` 후보만 위 4번 표로 보여 주고 묻는다. vault 미정이면 scope로 제안하고, 백링크가 있는 삭제는 링크를 어떻게 할지 묻는다

이 옵션은 한 번만 적용된다. 훅이 띄운 후보는 `review.json`의 `auto` 설정을 따른다(기본은 위 자동 처리).

후보 제안을 끄려면 `brain review --disable`, 다시 켜려면 `--enable`.

## resolve: 충돌 정리

동기화 중 같은 줄을 두 사람이 고치면 양쪽 내용이 `> [!conflict] c-...` 블록으로 남는다. SessionStart 출력이나 `brain conflicts`로 보인다.

1. 블록의 두 내용과 노트 나머지를 읽고 합친 안을 보여 준다. 서로 모순이면 어느 쪽을 택할지 묻는다(Decision이면 날짜가 늦은 쪽, 명시적으로 번복한 쪽, owner 순으로 제안)
2. 확인받으면 블록을 합친 내용으로 바꾼다. frontmatter 블록이면 frontmatter 값을 고치고 블록을 지운다
3. `brain lint`로 미해결 충돌이 없는지 확인한다

## update: 도구 갱신

도구와 이 스킬은 훅이 자동으로 갱신한다(세션 시작마다, 대화 중 1시간마다). `[brain] 도구 갱신 (N개 커밋): ...`이 뜨면 사용자에게 한 줄로 알린다.

- `/brain update`: `brain update`를 실행하고 결과를 한 줄로 전한다. "갱신하지 않음: 이 컴퓨터에서 고친 파일이 있음" 같은 이유가 나오면 그대로 전하고, 고친 내용을 버리지 않는다
- 받을 커밋만 보려면 `brain update --check`, 자동 갱신을 끄고 켜려면 `brain update --disable`, `--enable`

## visualize

`brain visualize` (`--vault <이름>`으로 하나만). 노트가 별, 링크가 빛의 줄기, 주제가 성운인 3D 화면이 열린다. 별을 누르면 본문과 백링크가 열린다. 특정 노트에서 열려면 `#select=<id>`, 타입별로 묶으려면 `#view=type`을 주소에 붙인다. 안내 음성은 로컬 모델로 녹음한다. 처음에는 모델(약 4.5GB)을 받느라 오래 걸리고, 그 뒤에도 브리핑이 바뀌면 1~2분 걸린다. 빨리 열어야 하면 `--no-voice`.

## 노트 형식

질문마다 Claude가 읽는 것은 INDEX.md 전체와 노트 1~2개다. 목차 한 줄과 노트 본문을 짧고 바로 쓸 수 있게 쓴다.

- 한 노트에 한 주제. 바뀌는 속도가 다른 사실(프로젝트 현황과 결정)은 나눈다
- `description`은 결론을 80자 이내로. 목차만 읽고 답할 수 있게
- 본문은 description에 없는 내용부터 쓴다. 첫 줄이 description을 되풀이하면 lint가 경고한다
- repo에서 알 수 있는 것(코드 구조, 설정 값)은 복사하지 않고 repo 이름과 repo 안 경로만 적는다
- 한 줄에 사실 하나, 불릿. 볼드, 장식, 반복 없음. 날짜는 절대 날짜
- 영어 이름, 약어, 옛 이름은 `aliases`에 (grep이 찾게)
- 본문에 H1을 쓰지 않는다(title과 중복)
- 고정 절은 Decision과 Project에만 쓴다. 나머지는 불릿 3~7줄이고, 600자를 넘을 때만 절로 나눈다

| type | 폴더 | 본문 절 |
|---|---|---|
| Decision | decisions/ (파일 이름 앞에 날짜) | 절: 결정(description에 없는 구체 내용), 이유(3개 이하), 버린 안, 다시 볼 조건. frontmatter에 date, status(active, superseded), superseded_by |
| Project | projects/ | 절: 목표, 현재 상태(날짜), 위치(repo 이름, URL), 결정(링크), 다음 할 일 |
| Concept | concepts/ | 불릿: 쓰는 법, 함정. 일반 지식은 쓰지 않는다 |
| Person, Org | people/, orgs/ | 불릿: 역할, 연락 경로, 관련 프로젝트 |
| Source | sources/ | frontmatter 포인터, 요약 불릿 3~5줄 |
| Journal | journal/ | 한 일 불릿. 남길 사실은 다른 노트로 옮긴다 |

```markdown
---
title: 세션 저장소는 Redis를 쓰지 않고 DynamoDB로
type: Decision
status: active
date: 2026-11-29
description: 운영할 서버를 늘리지 않으려고 세션도 DynamoDB TTL로 둔다
aliases: [session store, redis]
owner: someone@example.com
---

## 결정
세션은 DynamoDB 테이블 sessions에 TTL 1시간으로 저장한다

## 이유
- Redis를 쓰면 운영할 클러스터가 하나 늘어난다

## 버린 안
- ElastiCache Redis: 비용과 운영 부담

## 다시 볼 조건
세션 읽기가 초당 수천 건을 넘을 때

관련: [[auth-service]]
```

파일 이름은 ASCII kebab-case. 번복할 때는 옛 노트를 지우지 않고 `status: superseded`, `superseded_by`를 단다. 팀 vault 노트에는 `owner`(이메일 또는 이메일 앞부분)를 단다.

## Claude 자동 메모리와 나누기

- 자동 메모리: 나와 일하는 방식, 선호, 피드백. 매 세션 로드된다
- brain: 프로젝트 사실, 결정과 이유, 개념, 문서 포인터. 필요할 때 찾고, 다른 컴퓨터와 동료 세션도 같이 본다
