# AI CLI 모니터

<p align="center">
  <a href="README.md">English</a> | <strong>한국어</strong>
</p>

## 데모 화면

https://github.com/user-attachments/assets/cfc2fe47-fc19-4eb8-81c6-56ec02fed13a

▶ **[YouTube에서 소개 영상 보기](https://youtu.be/Nj9bGWEerjI)**

가상 프로젝트와 샘플 사용량으로 실행한 Windows 영문 데모입니다.

<img src="docs/images/monitor-demo.png" alt="AI CLI Monitoring Windows 데모. Claude, Antigravity, GPT의 샘플 사용량과 진행 중·완료·응답 대기 세션을 표시합니다." width="420">

### AI별 분리 창

AI마다 창을 따로 띄우고 서로 붙여 놓을 수 있습니다.

<img src="docs/images/split-windows.png" alt="Claude, GPT, Antigravity 창을 나란히 붙인 화면" width="860">

### 컴팩트 모드

세 AI의 남은 사용량, 초기화까지 남은 시간, 상태별 세션 수를 작은 창 하나에서 봅니다.

<img src="docs/images/compact-mode.png" alt="Claude, Antigravity, GPT의 사용량 막대와 초기화 시간, 세션 수를 보여주는 컴팩트 모드 화면" width="304">

### 데스크톱 펫과 사용자 스킨

**옵션 → 표시 설정 → 표시 모드**에서 **펫 모드**를 선택합니다. 기본 오피스 펫 옆에 Claude·GPT·Antigravity의 상태가 표시됩니다. 펫을 누르면 선택한 한도의 남은 비율과 초기화까지 남은 시간을 볼 수 있습니다. 서비스 행을 펼치면 세션 목록이 나오고, Antigravity에서는 Claude / GPT 공유 한도도 표시됩니다.

| 펫을 누르기 전 | 펫을 누른 뒤 |
| --- | --- |
| <img src="docs/images/pet-mode-before.png" alt="오피스 펫 오른쪽에 세 AI 상태가 표시된 화면" width="373"> | <img src="docs/images/pet-mode-after.png" alt="사용량 막대, 초기화까지 남은 시간, Antigravity의 Claude / GPT 공유 한도가 표시된 펫 상세 창" width="367"> |

**펫 관리**에서 캐릭터 크기, 애니메이션, 표시할 한도를 바꿀 수 있습니다. **펫 내보내기**로 예제 ZIP을 받고 PNG 또는 애니메이션 WebP로 바꾼 다음 **펫 가져오기**로 적용합니다. [펫 스킨 만들기](docs/pets.md)

#### 정글리안 햄스터 스킨

| 타이핑 중 | 승인 대기 |
| --- | --- |
| <img src="docs/images/hamster-pet-before.png" alt="세 AI 상태 옆에서 타이핑하는 도트 햄스터" width="373"> | <img src="docs/images/hamster-pet-after.png" alt="상세 창 아래에서 앞발을 들고 승인을 기다리는 햄스터" width="366"> |

1. [햄스터 스킨 ZIP 다운로드](https://raw.githubusercontent.com/rupicat/ai-cli-monitoring/main/assets/pets/djungarian-hamster.zip)에서 ZIP을 받습니다. Windows 배포본의 `_internal/assets/pets/djungarian-hamster.zip`에도 같은 파일이 들어 있습니다.
2. **옵션 → 표시 설정 → 화면 모드**에서 **펫 모드**를 선택합니다.
3. **펫 관리 → 펫 가져오기**에서 ZIP을 선택하고 **적용 및 저장**을 누릅니다. **펫 애니메이션**을 켜면 대기할 때 숨을 쉬고, 작업 중에는 타이핑하며, 승인이나 응답을 기다릴 때 앞발을 들고, 완료하면 통통 뜁니다.

### 옵션 화면

| 표시 설정 | 표시 항목 |
| --- | --- |
| <img src="docs/images/options-display.png" alt="펫 모드가 선택된 표시 설정. 스킨 미리보기, 캐릭터 크기, 가져오기와 내보내기, 애니메이션, 한도 표시 옵션" width="340"> | <img src="docs/images/options-visible.png" alt="AI 서비스별 사용량과 세션 목록 표시 설정" width="340"> |

| 연동 관리 | 플러그인 |
| --- | --- |
| <img src="docs/images/options-integrations.png" alt="Codex, Claude, Antigravity 훅 설치·복구·제거" width="340"> | <img src="docs/images/options-plugins.png" alt="세션 수와 남은 사용량을 외부 앱과 공유하는 설정" width="340"> |

| 알람 |
| --- |
| <img src="docs/images/options-alerts.png" alt="완료 알림과 사용 한도 알림, 서비스별 세션 완료·사용량 경고·초기화 알림음 설정" width="340"> |

## 주요 기능

평소 쓰던 터미널이나 앱에서 작업을 시작하고, 옆에 띄운 통합 창이나 AI별 분리 창에서 여러 프로젝트의 진행 상황을 확인할 수 있습니다.

| 서비스 | 사용량 | 세션 |
| --- | --- | --- |
| Claude | 남은 한도와 초기화 시각 | 작업 중·승인 및 응답 대기·완료 |
| Codex (화면의 GPT) | 남은 한도와 초기화 시각 | 작업 중·승인 및 응답 대기·완료 |
| Antigravity | Gemini 및 Claude/GPT의 5시간·주간 한도 (로그인된 agy 1.5.22 이상) | 작업 중·승인 및 응답 대기·완료 |

- Claude·Codex·Antigravity 사용량은 [옵션](#옵션)에서 정한 주기마다 갱신합니다. **↻**로 즉시 갱신할 수 있고, 버튼 위에 마우스를 올리면 마지막 갱신 이후 지난 시간을 확인할 수 있습니다. 사용량 카드를 접으면 서비스 제목줄에서 남은 한도를 볼 수 있습니다.
- 세션에는 모델, 기록된 추론 수준, 현재 작업 미리보기를 표시합니다. 같은 작업 폴더 아래 세션을 모으고, 서브 에이전트는 자기 부모 세션 아래에 표시합니다. 완료되거나 중단된 서브 에이전트는 30분 뒤 목록에서 빠집니다.
- **내 응답 필요**에서 승인이나 답변을 기다리는 세션을 모아 봅니다. 완료한 세션은 하나씩 확인할 수 있고, 해당 AI 앱을 보는 동안 화면에 보이는 완료 표시가 자동으로 확인 처리됩니다.
- **옵션 → 표시 설정**에서 **UI 컴팩트 모드**를 켜면 개별 세션 제목 없이 사용량 막대와 초기화 시간, 상태별 세션 수를 볼 수 있습니다.
- **옵션 → 표시 설정 → 동작**에서 GPT와 Antigravity의 한도 초기화 후 자동 재개를 각각 켤 수 있습니다. 둘 다 기본값은 꺼짐입니다. Antigravity는 Gemini CLI 대화에 적용됩니다.
- **옵션 → 플러그인**에서 다른 앱과 세션 건수 및 남은 사용량을 공유할 수 있습니다. [개발자 연동 가이드](docs/external-integrations.md)와 [Stream Deck 설정](docs/stream-deck.md)을 참고하세요.
- 자주 보는 세션은 핀으로 고정합니다. 언어, 테마, 표시 항목, 알림음 등은 [옵션](#옵션)에서 바꿉니다.

## Windows에서 시작하기

Windows x64용 0.18.3 설치형 EXE나 포터블 ZIP을 다운로드합니다. 두 배포본에는 Python 실행 환경이 들어 있습니다. [릴리스 노트와 SHA-256 체크섬](https://github.com/rupicat/ai-cli-monitoring/releases/tag/v0.18.3)

| 배포 파일 | 실행 방법 |
| --- | --- |
| **[설치형 EXE](https://github.com/rupicat/ai-cli-monitoring/releases/download/v0.18.3/ai-cli-monitor-0.18.3-windows-x64-setup.exe)** | 설치 프로그램을 실행한 뒤 시작 메뉴에서 **AI CLI Monitoring**을 엽니다. |
| **[포터블 ZIP](https://github.com/rupicat/ai-cli-monitoring/releases/download/v0.18.3/ai-cli-monitor-0.18.3-windows-x64.zip)** | 폴더째 압축을 풀고 **AI CLI 모니터.exe**를 실행합니다. 훅 실행 파일과 `_internal` 폴더는 EXE 옆에 둡니다. |

내려받은 파일의 SHA-256 값을 릴리스 노트의 체크섬과 비교할 수 있습니다. 설치형 EXE는 코드 서명되지 않았습니다.

### 소스에서 실행하거나 직접 빌드

**Python 3.10 이상**을 설치하고 `python -m pip install PySide6-Essentials`로 PySide6를 넣은 뒤 저장소의 `start.cmd`를 실행합니다. PowerShell에서 샘플 데이터로 시작하려면 다음 명령을 사용합니다.

```powershell
python -B .\ai_cli_monitor.py --demo
```

[빌드 환경 준비](docs/releases.md#windows-빌드) 후 아래 명령으로 설치형과 포터블을 함께 만들 수 있습니다. `--iscc`를 생략하면 ZIP만 빌드합니다.

```powershell
python scripts/build_windows.py --iscc 'C:\경로\ISCC.exe'
```

버전 변경과 태그 규칙은 [릴리스 가이드](docs/releases.md)를 참고하세요.

## Mac에서 시작하기

Mac용 배포 파일은 아직 없습니다. [소스에서 실행하거나 앱을 직접 빌드](#소스에서-실행하거나-앱을-직접-빌드)를 따라 앱을 직접 빌드해 사용하세요.

- 모니터 아이콘은 메뉴 막대에 나타납니다. **✕** 또는 **Esc**를 누르면 창이 숨고, 메뉴 막대 메뉴의 **AI CLI 모니터 열기**나 Dock 아이콘을 눌러 다시 엽니다. 끄려면 같은 메뉴의 **종료**를 누릅니다.
- 설정과 세션 기록은 `~/Library/Application Support/AI CLI Monitor/data/`에, 로그는 `~/Library/Logs/AI CLI Monitor/usage.log`에 저장합니다.
- 훅은 앱의 위치로 등록됩니다. 앱을 옮겼으면 **옵션 → 연동 관리**에서 **복구**를 누르고, 앱을 지우기 전에는 서비스마다 **제거**를 누릅니다.

### 소스에서 실행하거나 앱을 직접 빌드

**Python 3.10 이상**을 설치한 뒤 저장소 폴더에서 패키지를 넣고 샘플 데이터로 시작합니다.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-macos.txt
.venv/bin/python ai_cli_monitor.py --demo
```

내 세션을 모니터링하려면 `.venv/bin/python ai_cli_monitor.py`를 실행합니다. 애플 실리콘을 포함해 사용 중인 Mac의 프로세서용 앱 ZIP과 체크섬은 아래 명령으로 만듭니다.

```bash
.venv/bin/python -m pip install -r requirements-build.txt
.venv/bin/python scripts/build_macos.py
```

ZIP은 `dist/ai-cli-monitor-<버전>-macos-<프로세서>/`에 생깁니다. 애플 실리콘에서는 `macos-arm64`입니다. 압축을 풀고 서비스를 연결하기 전에 **AI CLI Monitor**를 응용 프로그램 폴더로 옮깁니다. 애플 실리콘에서 빌드한 앱은 아직 확인하지 않았습니다. 빌드가 확인하는 항목은 [릴리스 가이드의 macOS 빌드](docs/releases.md#macos-빌드)를 참고하세요.

## 세션 상태 연동

1. 모니터에서 **옵션 → 연동 관리**를 엽니다.
2. 세션을 보고 싶은 서비스마다 **설치**를 누릅니다. 앱을 옮겼거나 등록이 빠졌으면 **복구**를 사용합니다.
3. 연결한 AI에서 새 작업을 시작한 뒤, 모니터에 작업 중 표시가 뜨고 작업이 끝났을 때 완료 표시로 바뀌는지 확인합니다.

### Codex 세션 상태

Codex 훅을 설치한 뒤 **설정 → Hooks** 또는 CLI의 `/hooks`에서 모니터 훅을 검토하고 신뢰하세요. 그런 다음 모니터에서 보고 싶은 Codex 세션에 새 요청을 보냅니다.

macOS에서는 Codex가 ChatGPT 앱에 들어 있습니다. 신뢰하기 전에는 Codex가 훅을 실행하지 않아 세션 목록에 나타나지 않습니다.

- ChatGPT 앱의 **설정 → Hooks**는 앱에 프로젝트가 있어야 훅 목록을 보여줍니다. 프로젝트가 없으면 "훅을 찾을 수 없음"이 표시되므로 먼저 프로젝트를 하나 만듭니다.
- 터미널에서 ChatGPT 앱에 들어 있는 Codex CLI를 실행해도 신뢰할 수 있습니다. 시작할 때 나오는 **Hooks need review**에서 모니터 훅인지 확인하고 **Trust all and continue**를 고르거나, `/hooks`에서 검토합니다.

```bash
/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex
```

포터블에서 설치형으로 바꿀 때는 기존 앱을 종료하고, 설치형 앱의 **연동 관리 → 복구**를 실행합니다. 모니터가 등록한 훅은 새 경로로 교체됩니다. 설치형을 제거하기 전에는 연동 관리에서 사용 중인 연결을 **제거**할 수 있습니다.

### Claude 사용량 경고

**↻**를 눌러도 Claude 제목 옆 빨간 경고가 남아 있으면 마지막으로 저장된 사용량이 표시되고 있을 수 있습니다. Windows PowerShell에서 Claude Code CLI의 로그인 상태를 확인합니다.

```powershell
claude auth status --text
```

로그아웃 상태라면 `claude auth login`을 실행한 뒤 브라우저에서 **Claude 구독 계정**으로 로그인합니다. CLI가 `/login`을 안내하면 `claude`를 실행하고 Claude 입력창에 `/login`을 입력합니다. 로그인한 뒤 모니터에서 **↻**를 누릅니다. 새 사용 한도가 들어오면 빨간 경고가 사라집니다. [Claude Code CLI 공식 문서](https://code.claude.com/docs/en/cli-reference)

## 세션 폴더, 미리보기와 상태 표시

- 서비스별로 세션을 작업 폴더 아래에 모읍니다. 폴더 제목줄 맨 오른쪽 꺾쇠로 접고 펼칩니다. 상태별 개수는 접었을 때만 표시합니다. 같은 폴더의 독립 세션은 같은 깊이에 표시합니다. Claude·Codex·Antigravity 모두 부모 관계가 기록된 서브 세션은 고정해도 부모 아래에 유지합니다. 고정한 독립 세션은 폴더 위쪽에 표시합니다. 완료 묶음을 펼쳐 각 세션을 따로 확인할 수 있습니다.
- 새 작업이 시작되면 해당 세션의 이전 완료 미리보기를 지웁니다. **작업 시작**을 표시하다가 첫 공개 진행 멘트가 나오면 그 첫 문장으로 바꿉니다. 완료 후에는 이번 작업의 최종 답변 첫 문장부터 최대 두 줄을 표시하고, 더 이어지는 내용이 있으면 말줄임표를 붙입니다. 최종 답변을 가져올 수 없으면 최근 요청을 표시할 수 있습니다.
- **초록색 점멸**은 작업 중이며 Codex의 자동 권한 검토도 포함합니다. **분홍색 점멸**은 사용자 승인이나 응답 대기, **파란색 점**은 확인할 완료 건, **깜빡이지 않는 회색 고리**는 대기 상태입니다. 부모와 서브 에이전트의 점은 각각 자기 상태를 따릅니다.
- 완료된 줄을 누르면 **누른 세션의 해당 완료만** 확인 처리되고, 해당 AI 앱이 실행 중이면 앞으로 가져옵니다. 다른 세션의 파란 점은 남아 있고, 같은 세션에서 새 작업이 끝나면 다시 표시됩니다.
- Claude·Codex·Antigravity의 새 완료가 해당 AI 앱이 앞에 있는 동안 화면에 3초 보이면 자동으로 확인 처리됩니다. 트레이에 숨겼거나 다른 페이지에 있거나 스크롤로 가려졌거나 **내 응답 필요** 필터로 빠진 완료는 세지 않고, 다시 보일 때 3초를 처음부터 셉니다. 그 전에 다른 앱으로 이동하면 완료 표시가 남습니다.
- 대기 요청이 생기면 상단 오른쪽에 **내 응답 필요**와 건수가 표시됩니다. 눌러서 세 서비스의 요청을 모아보고, **전체 세션**으로 돌아갈 수 있습니다.
- Windows에서 **✕** 또는 **Esc**를 누르면 창을 트레이에 숨깁니다. 트레이 아이콘을 누르면 다시 열립니다.

## 옵션

도구 모음의 **옵션** 버튼을 누릅니다. 테마, 글자 크기, 불투명도는 바꾸는 즉시 모니터에 미리 보입니다. **적용 및 저장**을 누르면 저장되고, **취소**나 **Esc**를 누르면 바꾼 내용이 버려집니다. **연동 관리**의 변경은 바로 저장됩니다.

### 표시 설정

| 항목 | 설명 |
| --- | --- |
| **언어** | 화면을 English나 한국어로 표시합니다. |
| **색상 테마** | 네이비, 블랙, 화이트, 웜 크림, 슬레이트 블루 중에서 고릅니다. |
| **텍스트 크기** | 80%~150%를 10% 단위로 고릅니다. |
| **창 불투명도** | 40%~100%를 5% 단위로 조절합니다. |
| **표시 모드** | 기본 창과 **펫 모드**를 전환합니다. 펫 모드를 선택하면 **펫 관리**가 나타납니다. |
| **창 배치** | **통합 창** 또는 **AI별 분리 창**을 선택합니다. 분리 창을 좌우나 위아래로 가까이 옮기면 서로 붙습니다. 도구 모음의 **창 떼기**로 다시 분리할 수 있습니다. 앱을 다시 열어도 각 창의 위치와 붙인 배치가 유지됩니다. |
| **창 높이 자동 조절** | 켜면 목록에 맞춰 모니터의 사용 가능한 영역 아래쪽까지 창 높이가 늘거나 줄고, 가로 폭은 드래그로 조절합니다. 끄면 현재 높이를 유지하며 가로·세로를 직접 조절합니다. 목록이 창보다 길면 상단 도구 모음은 고정되고 목록만 스크롤됩니다. |
| **사용량 갱신 주기 (초)** | Claude·Codex·Antigravity 사용량을 갱신하는 간격입니다. 30~3600초, 기본값은 60초입니다. |
| **UI 컴팩트 모드** | 세 AI를 작은 창 하나에 모아 얇은 사용량 막대와 초기화 시간, 상태별 세션 수를 표시합니다. 끄면 기존 창 배치로 돌아갑니다. |
| **GPT 한도 초기화 후 자동 재개** | 기본값은 꺼짐입니다. 한도 초기화가 확인되면 같은 대화에서 한 번만 이어서 진행합니다. 수동으로 먼저 이어간 대화는 건너뜁니다. |
| **Antigravity 한도 초기화 후 자동 재개** | 기본값은 꺼짐입니다. Antigravity CLI에서 시작한 Gemini 대화에 적용됩니다. |
| **잔여 한도 색상 표시 및 알람 기준** | 남은 비율이 설정값 이하면 막대와 숫자가 경고색으로 바뀝니다. 잔여 한도 알림을 켜면 같은 기준으로 알림을 울립니다. 기본값은 20%입니다. |
| **Windows 시작 시 자동 실행** | Windows에 로그인하면 모니터를 시작합니다. Windows에서만 사용할 수 있습니다. |
| **세션 목록 페이징** | 서비스별 세션 목록을 페이지로 나눕니다. **AI별 페이지당 행 수**에서 Claude, Antigravity, GPT의 행 수를 정합니다(기본 6). 끄면 모든 세션을 하나의 스크롤 목록에서 봅니다. **내 응답 필요**는 세 서비스의 대기 세션을 페이지 없이 한 목록에 보여줍니다. |

### 표시 항목

서비스마다 화면에 보일 항목을 고릅니다. Claude·Antigravity·GPT(Codex)의 사용량과 세션 목록을 각각 켜고 끌 수 있습니다. Antigravity 사용량을 끄면 한도 조회도 멈춥니다. 자동 재개를 켠 경우에는 초기화를 확인하기 위해 한도를 조회합니다.

### 연동 관리

앱 버전과 Codex, Claude, Antigravity의 훅 상태(**미설치**, **설치됨**, **복구 필요**, **설정 확인 필요**)를 보여줍니다. 서비스마다 **설치**, **복구**, **제거**를 누릅니다. [세션 상태 연동](#세션-상태-연동)을 참고하세요.

### 알람

| 항목 | 설명 |
| --- | --- |
| **AI 작업 완료 알림음 켜기** | 최상위 세션이 끝나면 알림음을 울립니다. 서브 에이전트 완료에는 울리지 않습니다. |
| **사용 한도 알림** | 초기화와 잔여 한도 알림을 각각 켭니다. 새 조회에서 변화가 확인되면 한도 주기마다 한 번 해당 서비스 음원으로 알립니다. 두 알림 모두 기본은 꺼져 있습니다. |
| **Codex · Claude · Antigravity** | **파일 선택**으로 각 서비스의 세션 완료·사용량 경고·사용량 초기화에 사용할 PCM WAV 음원을 각각 고르고, **미리 듣기**로 들어 보고, **Default**로 기본 음원으로 되돌립니다. |

### 플러그인

이 탭에서 공유를 켜면 다른 로컬 앱에서 세션 건수와 남은 사용량을 읽을 수 있습니다. [개발자 연동 가이드](docs/external-integrations.md)와 [Stream Deck 설정](docs/stream-deck.md)을 참고하세요.

## 설정 저장과 지원 범위

- Windows 설정과 세션 기록은 실행 파일 또는 소스 옆의 `data/`에 저장합니다. 앱을 새 버전으로 교체할 때는 이 폴더를 보관하세요.
- Mac의 설정과 세션 기록은 사용자 Library 폴더에 저장합니다. [Mac에서 시작하기](#mac에서-시작하기)를 참고하세요.

## 라이선스

[Apache License 2.0](LICENSE)은 소스 코드에 적용됩니다.

- **기본 알림음**은 이 프로젝트용으로 AI를 사용해 생성했습니다. 이 내용은 음원의 출처를 밝히는 고지이며, 소스 코드 라이선스는 음원에 적용되지 않습니다. [음원 파일](assets/sounds)
- **서비스 아이콘**은 모니터링 대상 서비스를 식별하는 데 사용합니다. AI CLI 모니터는 독립 프로젝트입니다. 아이콘과 상표는 각 서비스 제공자의 자산이며, 각 제공자의 브랜드 지침이 적용됩니다. 동봉된 아이콘 파일의 별도 재배포 허용 여부는 확인되지 않았습니다. [OpenAI](https://openai.com/brand/) · [Anthropic](https://www.anthropic.com/legal/trademark-guidelines) · [Google](https://about.google/brand-resource-center/guidance/)
