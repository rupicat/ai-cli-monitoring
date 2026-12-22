# 모니터 화면 구조

Windows와 macOS의 모니터 화면은 PySide6(Qt)로 그린다. 이 문서는 화면 코드가 어디에 있고 무엇을 맡는지, 어떤 입구로 테스트하는지 적는다. 세션 기록, 훅, 사용량 조회, 설정 저장처럼 화면 밖 코드는 다루지 않는다.

## 폴더 구조

| 폴더 | 둘 파일 | 이유 |
| --- | --- | --- |
| `monitor_app/` | `session_display.py`, `usage_display.py`, `window_geometry.py`, `service_focus.py`, `display_options.py` | Qt를 import하지 않는 표시 계산과 옵션 저장이다. 화면 밖 모듈(`session_tree`, `monitor_usage`)과 같은 층에 둔다. |
| `monitor_app/os_integration/` | `windows_instance.py`, `windows_app_switch.py`, `windows_caption.py`, `windows_topmost.py`, `macos_instance.py`, `macos_app_switch.py` | Qt가 제공하지 않는 운영체제 기능이다. Qt를 import하지 않고, 결과는 콜백으로만 넘긴다. 표준 라이브러리 `platform`과 헷갈리지 않도록 폴더 이름을 `os_integration`으로 정한다. |
| `monitor_app/qt/` | 아래 파일 목록의 `qt/` 파일 | 위젯을 만들고 그리는 코드다. |
| 루트 | `ai_cli_monitor.py`, `ai_cli_monitor.pyw`, `start.cmd` | 진입점이다. `monitor_app.ai_cli_monitor.main_gui()`가 `qt.app.run_app()`을 부른다. |

## 파일 목록

### 표시 계산과 옵션 저장

| 파일 | 책임 한 문장 |
| --- | --- |
| `monitor_app/session_display.py` | 세션 줄의 상태 점·배지 색, 활동 시각 문구, 응답 필요 목록, 줄 스타일 강도를 계산한다. |
| `monitor_app/usage_display.py` | 사용량 카드의 문구, 오래됨 표시, 남은 비율 색을 계산한다. |
| `monitor_app/window_geometry.py` | 창의 첫 위치, 작업 영역 안 맞춤, 자동 높이를 계산한다. |
| `monitor_app/service_focus.py` | AI 앱 전환을 나타내는 `ServiceFocus`(앞에 온 AI 앱, 다른 앱이면 `None`)와 실행 파일에서 서비스를 고르는 규칙을 정한다. |
| `monitor_app/display_options.py` | 적용한 옵션을 저장한다: 설정 파일과 Windows 자동 실행 바로가기를 함께 바꾸고, 설정 저장이 실패하면 자동 실행을 되돌린다. 창 위치와 고정 목록은 유지한다. 자동 높이에서 수동 높이로 바꿀 때는 그 순간의 높이를 옵션과 함께 저장한다. |

### 운영체제 연동

| 파일 | 책임 한 문장 |
| --- | --- |
| `monitor_app/os_integration/windows_instance.py` | Windows에서 모니터가 하나만 실행되게 잠그고, 두 번째 실행의 창 표시 요청을 전달한다. 요청은 이름 있는 이벤트로 받는다. |
| `monitor_app/os_integration/windows_app_switch.py` | Windows의 전면 앱 변경을 감지해 `ServiceFocus`를 콜백으로 넘긴다. 이름을 알 수 없는 창은 알리지 않고, `current_service()`는 알 수 없으면 `None`을 돌려준다. |
| `monitor_app/os_integration/windows_caption.py` | Windows 옵션 창의 제목 표시줄 색을 테마에 맞춘다. |
| `monitor_app/os_integration/windows_topmost.py` | Windows에서 다른 창에 가려진 창을 활성화하지 않고 다시 맨 위로 올린다. Qt에는 초점을 가져오지 않고 항상 위 순서만 되살리는 기능이 없다. |
| `monitor_app/os_integration/macos_instance.py` | macOS에서 모니터가 하나만 실행되게 잠그고, 두 번째 실행의 창 표시 요청을 전달한다. |
| `monitor_app/os_integration/macos_app_switch.py` | macOS의 앱 활성화를 감지해 `ServiceFocus`를 콜백으로 넘긴다. Qt에는 다른 앱의 활성화를 알리는 기능이 없어 PyObjC를 쓴다. |

### Qt 화면

| 파일 | 책임 한 문장 |
| --- | --- |
| `monitor_app/qt/app.py` | Qt 앱을 만들고 실행 잠금·트레이·앱 전환 감지를 창에 연결한 뒤, 종료 결과(`quit`·`restart`)를 돌려준다. 이미 실행 중이면 창을 만들지 않고 `already_running`을 돌려준다. |
| `monitor_app/qt/tray.py` | 트레이·메뉴 막대 아이콘과 메뉴·알림을 표시하고 선택을 신호로 내보낸다. |
| `monitor_app/qt/main_window.py` | 모니터 창을 조립하고 1초 갱신과 트레이·앱 전환 명령을 처리한다. 사용량·세션을 읽는 객체를 시작하고 종료 때 순서대로 멈춘다. 옵션 창을 열어 미리보기를 창에 비추고, 저장된 설정을 반영한다. 창은 위치·크기만, 세션 갱신은 고정 목록만 파일에 고쳐 쓴다. 옵션은 표시 설정과 수동 높이의 시작값을 저장하므로(`monitor_preferences.update_preferences`) 동시에 저장해도 서로 덮어쓰지 않는다. |
| `monitor_app/qt/section_header.py` | 서비스 섹션 머리글(아이콘·이름과 서비스 색 줄무늬 띠)을 그린다. |
| `monitor_app/qt/window_frame.py` | 테두리 없는 창의 이동·크기 조절과 본문 스크롤 높이를 관리하고, 사용자가 정한 위치·크기를 신호로 알린다. 저장은 설정을 가진 `main_window`가 한다. |
| `monitor_app/qt/theme.py` | 테마 색과 글자 배율로 Qt 스타일시트를 만들고, 위젯에 스타일시트가 찾는 역할 표지를 붙인다. 옵션 창의 스타일시트와 입력 컨트롤용 팔레트도 여기서 만든다. |
| `monitor_app/qt/session_list.py` | 서비스별 세션 목록의 폴더·페이지·고정 핀·미리보기 줄을 그린다. |
| `monitor_app/qt/session_dot.py` | 세션 상태 점을 그리고 작업 중인 점을 깜빡인다. |
| `monitor_app/qt/completion_acknowledgment.py` | 해당 AI 앱이 앞에 있는 동안 화면에 3초 보인 새 완료를 확인 처리한다. 앞의 앱과 화면에 보이는 줄은 `main_window`가 알려 준다. |
| `monitor_app/qt/usage_panel.py` | Claude·Codex 사용량 카드와 남은 비율 막대를 그린다. 마지막으로 읽은 사용량(Codex 조회 결과 큐 포함)을 가진다. 데모에서는 Claude 사용량 갱신 경고를 숨긴다. |
| `monitor_app/qt/options_window.py` | 옵션 창의 표시 설정·섹션·알람 탭을 보여 주고, 표시 설정을 모니터 창에 미리 비추며, 적용한 값을 저장한다. 화면이 낮으면 탭 안을 스크롤한다. |
| `monitor_app/qt/integration_tab.py` | 옵션 창의 연동 관리 탭에서 훅 설치·복구·제거를 처리한다. |

### 빌드와 고지

| 파일 | 내용 |
| --- | --- |
| `usage.spec` | Windows 폴더와 macOS `.app`을 한 파일에서 만든다. 쓰지 않는 Qt 모듈·플러그인·번역을 빼고 라이선스 고지를 넣는다. |
| `scripts/build_windows.py`, `scripts/build_macos.py` | 번들을 빌드해 버전과 필수 파일을 확인하고 배포 파일과 SHA-256 체크섬으로 묶는다. |
| `requirements-build.txt`, `requirements-macos.txt` | 빌드 도구와 `PySide6-Essentials`, macOS의 PyObjC를 적는다. |
| `licenses/QT-NOTICE.txt`, `licenses/LGPL-3.0.txt`, `licenses/GPL-3.0.txt` | Qt·PySide6를 LGPL-3.0으로 쓴다는 고지와 라이선스 원문이다. 번들의 `licenses/qt/`에 들어가고, PySide6·Shiboken6 패키지의 구성 요소 목록(SPDX)이 `licenses/qt/sbom/`에 함께 들어간다. |

## 테스트 입구

Qt 화면 테스트는 화면 없는 실행 모드(`QT_QPA_PLATFORM=offscreen`)에서 실제 위젯을 만든다. 클릭과 입력은 `QTest`로 보낸다. 위젯은 `setObjectName`으로 붙인 이름으로 찾는다. 소스 텍스트를 잘라 실행하지 않는다.

| 공개 입구 | 확인할 동작 |
| --- | --- |
| `session_display.activity_text()`, `attention_rows()`, `mix_color()`, 배지 함수 | 상태와 시각에 맞는 문구·색·응답 필요 목록이 나온다. |
| `usage_display.stale_message()`, `claude_quotas()`, `quota_color()` | 갱신 시각이 오래되면 오래됨 문구가 붙고, 남은 비율이 설정한 잔여 한도 기준 이하면 경고 색을 고른다. |
| `window_geometry.initial_geometry()`, `fit_height()` | 저장된 위치가 화면 밖이면 작업 영역 안으로 옮기고, 본문이 작업 영역보다 크면 스크롤 높이로 맞춘다. |
| `service_focus.focused_service()` | `claude.exe`·`Claude`·ChatGPT 안의 Codex·`Antigravity`는 해당 서비스가 되고, 다른 앱은 `None`이다. |
| `InstanceLock.acquire()` | 두 번째 잠금은 실패하고 첫 실행에 창 표시 요청이 한 번 간다. Windows와 macOS 각각 운영체제 API를 가짜로 바꿔 확인한다. |
| `AppSwitchWatch.start(on_switch)`, `current_service()` | 가짜 활성화 이벤트를 넣으면 `ServiceFocus`가 한 번 전달되고, `stop()` 뒤에는 전달되지 않는다. 콜백 안에서 Qt를 호출하지 않는다. 앞의 앱을 알아내는 도중 창이 바뀌면 `current_service()`는 `None`이다. |
| `qt.app.run_app(demo=True)` | 데모 창이 뜨고, 트레이 메뉴의 종료·재시작이 `quit`·`restart`를 돌려주며, 창이 메모리에서 정리된다. |
| `qt.session_list.SessionList.render(dot_state, status, status_color, items, language=, page_size=, keep_folder_context=)` | 폴더 접기, 페이지, 고정 핀, 완료 줄 클릭 확인 처리를 확인한다. 핀 클릭은 `pin_toggled`, 완료 줄 클릭은 `acknowledged` 신호로 나온다. `page_size=None`은 페이지를 나누지 않는다. |
| `qt.usage_panel.UsagePanel.show_claude()`, `read_updates()`·`show_codex()` | 남은 비율·막대 색(설정한 잔여 한도 기준 이하는 경고색), 사용량 없음 안내, 오래된 Claude 사용량 표시, Codex 조회 중·오류 문구를 확인한다. |
| `qt.main_window.MainWindow.watch_completion_focus(current_service)`와 `service_focused()` | 해당 AI 앱이 앞에 있고 화면에 보이는 새 완료만 3초 뒤 확인 처리한다. 세는 동안 0.25초마다 앞의 앱과 줄을 확인한다. 트레이·다른 페이지·필터로 잠깐이라도 가려졌거나, 앞의 앱을 알 수 없거나 다른 앱이면 다음에 보일 때 3초를 다시 센다. 앞의 앱을 모르는 동안에는 갱신마다 다시 알아보고, 그동안 보인 완료를 본 것으로 치지 않는다. 조회 실패는 이어지는 동안 한 번만 기록한다. 저장에 실패하면 다시 시도한다. |
| `qt.session_dot.SessionDots.set_state()` | 점이 대칭인 원·고리로 그려지고, 화면에 보이는 진행 중 세션의 점만 깜빡인다. |
| `qt.main_window`의 `attention_filter` 버튼 | 응답 필요 건수가 있거나 필터가 켜져 있는 동안 보이고, 누르면 대기 세션만 남는다. |
| `qt.main_window.MainWindow.refresh_display()` | 1초 갱신 한 번을 실행한다. 한 단계가 실패해도 나머지 단계가 돌고, 같은 실패는 한 번만 기록한다. |
| `monitor_preferences.update_preferences()` | 이름을 준 설정만 파일에서 바꾸고 나머지는 파일에 있던 값을 그대로 둔다. |
| `qt.window_frame.WindowFrame` | 끌어서 옮기고 크기를 바꾸면 바뀐 `window_x`·`window_y`·`window_width`·`window_height`를 `placed` 신호로 알린다. `qt.main_window.MainWindow`가 그 값을 저장한다. 자동 높이에서는 가로만 조절할 수 있다. 수동 높이에서는 가로·세로를 조절할 수 있고, 위아래로 붙은 창은 다른 창이 쓰지 않는 높이를 쓰며 두 창 사이의 경계는 위 창의 높이를 조절한다. 목록이 달라져도 높이는 유지된다. 데모는 설정 파일을 저장하지 않는다. |
| `qt.options_window.OptionsWindow`의 `save_button`·`cancel_button`과 이름 붙인 입력 컨트롤 | 잘못된 입력은 저장하지 않고 오류를 보여 준다. 정상 입력은 백그라운드에서 `display_options.save_display_options`로 저장하고 `saved` 신호로 알린다. 테마·글자 크기·불투명도는 바꾸는 즉시 `previewed` 신호로 나가고, 취소하면 저장하지 않는다. 자동 실행 되돌리기는 `save_display_options` 자체 테스트가 확인한다. |
| `qt.integration_tab.IntegrationTab.refresh()`와 `integration_<동작>_<서비스>` 버튼 | 서비스 상태에 맞는 문구와 버튼만 켜지고, 버튼은 훅을 바로 바꾼 뒤 결과나 오류를 탭에 적는다. 데모는 읽지도 바꾸지도 않는다. |
| `qt.main_window`의 `options_button` | 옵션 창을 하나만 연다. 미리보기는 창 모양에만 비치고, 취소하면 저장된 모양으로 돌아간다. 저장하면 언어·창 높이 모드·갱신 주기·페이지 크기·표시 항목이 바로 반영되고 `language_changed` 신호가 트레이 메뉴 언어를 바꾼다. |

다른 앱을 앞에 둔 채 세션이 갱신되어도 모니터 글자가 사라지지 않아야 한다. 이 동작은 자동 테스트로 잡을 수 없으므로 실기에서 확인한다.

## 분리 근거

| 쟁점 파일 | 바뀌는 이유 | 상태 주인 | 호출 방향 | 나누거나 함께 두는 근거 | 공개 테스트 입구 |
| --- | --- | --- | --- | --- | --- |
| `session_display.py`, `usage_display.py`, `window_geometry.py` | 표시 규칙(색, 문구, 위치 계산)이 바뀔 때 | 상태 없음 (순수 함수) | Qt 화면 → 계산 함수 | 위젯 없이 테스트할 수 있는 계산이라 위젯 파일과 따로 둔다. 세 파일은 서로 부르지 않고 다루는 대상(세션·사용량·창)이 달라 하나로 합치지 않는다. | 각 함수 |
| `service_focus.py` | AI 앱 실행 파일 이름 규칙이 바뀔 때 | 상태 없음 | `windows_app_switch`·`macos_app_switch` → `focused_service()`, 창 → `ServiceFocus` | 두 운영체제가 같은 규칙과 자료형을 쓰므로 한 파일에 모은다. | `focused_service()` |
| `os_integration/*_instance.py`와 `*_app_switch.py` | 잠금 방식이나 감지 API가 바뀔 때 | 잠금은 뮤텍스·`flock` 핸들, 전환 감지는 훅 스레드·관찰자 | `qt.app` → 각 객체. 각 객체 → 콜백 | 잠금과 전환 감지는 서로 부르지 않고 따로 시작하고 끝나므로 같은 운영체제 것도 한 파일로 합치지 않는다. 트레이 아이콘은 Qt가 맡으므로 운영체제 파일에 없다. | `acquire()`, `start(on_switch)` |
| `qt/tray.py`와 `qt/app.py` | 메뉴 항목이 바뀔 때 / 시작·종료 흐름이 바뀔 때 | 트레이는 `QSystemTrayIcon`, 앱은 종료 결과와 연결 상태 | `app` → `tray` 생성, `tray` → 신호 → `main_window` | 트레이는 신호만 내보내고 창을 모른다. 앱은 잠금·감지·트레이·창을 연결만 한다. 두 운영체제의 트레이를 Qt 하나로 그리므로 운영체제별로 나누지 않는다. | `run_app()`, 트레이 메뉴 동작 |
| `qt/main_window.py`와 `qt/window_frame.py` | 섹션 구성이 바뀔 때 / 창 이동·크기 규칙이 바뀔 때 | 창 조립·갱신과 설정은 `main_window`, 위치·크기·끌기 상태는 `WindowFrame` | `main_window` → `WindowFrame.fit_height()`. `WindowFrame`은 `placed` 신호만 내보내고 `main_window`를 부르지 않는다. | 프레임은 본문 내용을 모르고 높이만 받는다. 프레임이 설정을 직접 저장하면 두 파일이 서로를 부르게 되므로 저장은 `main_window`가 한다. | `WindowFrame`의 `placed` 신호, `MainWindow`의 저장 결과 |
| `qt/session_list.py`와 `qt/session_dot.py` | 목록 배치가 바뀔 때 / 점 모양·점멸이 바뀔 때 | 목록은 페이지·접힌 폴더·줄 위젯, 점은 점멸 타이머와 깜빡이는 점 목록 | `session_list` → `SessionDots.set_state()`. `main_window` → `SessionList.render()`·`reset_page()`, `SessionDots.sync()`(스크롤하거나 배치가 바뀐 뒤) | 세 서비스 목록이 하나의 점멸 타이머를 함께 쓰므로 점은 목록 밖에 둔다. | `render()`, `set_state()` |
| `qt/main_window.py`와 `qt/section_header.py` | 섹션 구성·갱신이 바뀔 때 / 머리글 모양이 바뀔 때 | 머리글은 상태 없음(색은 그릴 때 받아 온다) | `main_window` → `SectionHeader` 생성, `add_mark()`, `set_gap()` | 머리글 그리기는 창의 갱신·명령 상태를 쓰지 않고, 사용량·세션 목록처럼 스스로 그리는 위젯이라 따로 둔다. | 섹션 표시 설정 |
| `qt/options_window.py`와 `qt/integration_tab.py` | 표시 설정이 바뀔 때 / 훅 연동 방식이 바뀔 때 | 옵션 창은 미리보기와 되돌릴 값, 연동 탭은 서비스별 설치 상태 | `main_window` → `OptionsWindow` 생성, 종료 때 `abandon()`(진행 중인 저장을 돌려받아 끝날 때까지 기다린다). `OptionsWindow` → 신호 `previewed`·`saved`·`sound_preview` → `main_window`. `options_window` → `IntegrationTab` 생성, `refresh()`. `IntegrationTab` → 신호 `changed`(높이 다시 맞춤) | 연동 탭은 설정 저장과 관계없이 `hook_integrations`만 호출한다. 옵션 창은 창을 부르지 않고 신호만 내보내며, 현재 설정은 받은 함수로 읽는다. | 적용 버튼, 연동 버튼 |

## macOS `.app`

- **이름.** 번들은 `AI CLI Monitor.app`, 식별자는 `ai-cli-monitoring.monitor`다. 계정 이름 같은 개인 정보는 넣지 않는다. 데이터 폴더(`~/Library/Application Support/AI CLI Monitor`)와 같은 이름을 쓴다.
- **훅 실행 파일.** 번들 안에서도 이름이 `ai-cli-monitor-hook.exe`다. `hook_integrations`가 이 이름으로 자기 훅을 알아본다.
- **화면 없는 앱 표시.** PyInstaller는 콘솔 프로그램(훅)이 든 번들에 `LSBackgroundOnly`를 켠다. 창을 띄우는 앱이므로 `usage.spec`에서 끈다.
- **아이콘.** 저장소에 있는 가장 큰 그림이 Windows 아이콘 파일의 64픽셀이다. 빌드할 때 이를 키워 `.icns`를 만들므로 Finder와 Dock에서 흐리게 보인다. 큰 원본이 생기면 바꾼다.
- **지원 범위.** `PySide6-Essentials` 6.12.1의 macOS 패키지는 universal2다. 번들의 Python은 빌드한 Mac의 아키텍처를 따른다(Intel Mac에서 빌드하면 x86_64). 실행할 수 있는 가장 낮은 macOS 버전은 빌드에 쓴 Python과 PySide6가 정하며, 빌드한 Mac(macOS 15)에서만 확인했다.
- **서명.** PyInstaller의 임시(ad-hoc) 서명만 있다. Developer ID 서명과 공증은 하지 않는다.
- **빼는 Qt 파일.** PyInstaller는 import한 Qt 모듈만 담는다. 여기에 모든 Qt 프로그램에 딸려 오는 것 중 모니터가 쓰지 않는 것을 뺀다: `QtNetwork`·`QtDBus` Python 모듈, Qt 번역, PNG·ICO 밖의 그림 형식과 TLS·네트워크 상태·터치 입력 플러그인, 화면 없는 플랫폼 플러그인. Qt가 요청받을 때만 찾는 파일이라 없어도 실행에 지장이 없다. 플러그인이 참조하는 Qt 라이브러리(`QtNetwork`, `QtSvg`)는 번들에 포함한다.
