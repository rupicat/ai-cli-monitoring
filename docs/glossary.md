# 용어집

새 이름을 짓기 전에 이 표를 확인하고, 없는 개념이면 먼저 추가한다.

| 화면 용어 | 코드 이름 | 저장 키 또는 테이블 | API 경로 |
| --- | --- | --- | --- |
| 앱 표시 언어 | `monitor_i18n` | `settings.json`의 `language` | — |
| 모니터 설정 | `monitor_preferences` (`save_preferences`, 일부 설정만 고쳐 쓰는 `update_preferences`, 창이 스스로 저장하는 설정 목록 `WINDOW_OWNED`) | `settings.json` | — |
| Codex App Server 연결 | `codex_app_server` | — | `account/rateLimits/read`, `thread/read` |
| 공통 사용량 갱신 | `UsageRefreshSchedule` | `settings.json`의 `refresh_seconds` | — |
| 사용량 카드 접기와 제목줄 요약 | usage_summary | settings.json의 collapsed_usage | — |
| 사용 한도 알림 | quota_alerts / monitor_quota_notifications | settings.json의 notify_quota_reset, notify_quota_low | — |
| 사용량 조회와 갱신 | `monitor_usage` | — | — |
| Antigravity 사용량 조회 | `antigravity_usage` | — | `agy usage --json` |
| Claude 사용량 조회·저장 | `claude_usage` | `claude-usage.json` | — |
| Codex 세션 표시 상태 | `codex_status` | — | — |
| Codex 세션 기록 복구 | `codex_session_recovery` | — | — |
| Codex 세션 메타데이터 보완 | `codex_thread_metadata` | — | `thread/read` |
| Codex 세션 저장 | `codex_session_store` | `codex-status.json` | — |
| 공통 세션 상태 규칙 | `session_state` | — | — |
| CLI 세션 기록 감시 | `qt.session_record_watcher` | — | — |
| 누락 세션 조회·통합 | `session_discovery` | — | — |
| Claude 대화 기록 읽기 | `claude_transcript` | — | — |
| Claude 세션 기록 복구 | `claude_session_recovery` | — | — |
| Antigravity CLI 세션 기록 복구 | `antigravity_session_recovery` | — | — |
| 상태 JSON 저장 | `status_store` | — | — |
| Codex 승인 화면 재확인 조건 | `approval_watch_inputs` | — | — |
| 세션 상태 갱신 | `monitor_session_updates` | — | — |
| Stream Deck 세션 수 공유 | integration_status | data/integrations/status-v1.json | — |
| Stream Deck에서 AI 앱 열기 | open_service | — | --open-service |
| 완료 세션의 앱으로 이동 | activate_service | — | — |
| 서브 에이전트 접기 | _fold_subagents | — | — |
| 서브 에이전트 완료 표시 시간 | SUBAGENT_COMPLETION_SECONDS | — | 완료·중단 후 30분 |
| 내 응답 필요 | `attention_rows` | — | — |
| 세션별 완료 확인 | `session_id`, `updated_at` | `codex-status.json`의 `subagent_acknowledged_at` | — |
| 앱에 머무를 때 완료 확인 (해당 AI 앱이 앞에 있는 동안 화면에 3초 보인 새 완료를 확인 처리) | `CompletionAcknowledgment` / `qt.completion_acknowledgment`, 기다리는 시간 `GRACE_MS`, 세는 동안 확인하는 간격 `CHECK_MS` | — | — |
| 완료 확인 다시 저장 (확인을 저장하지 못했을 때) | `RETRY_MS` / `qt.completion_acknowledgment` | — | — |
| 앞의 앱 조회 실패 (이어지는 동안 한 번만 기록) | 로그 `FOREGROUND_LOOKUP_FAILED` / `qt.completion_acknowledgment` | — | — |
| 화면에 보이는 세션 줄 | `SessionList.rows_in_view` | — | — |
| 완료 답변 미리보기 | `session_reply` | `reply_preview` | — |
| Antigravity 답변 기록 | `antigravity_reply` | `reply_step_floor` | — |
| Antigravity 작업 시작 위치 | `antigravity_reply` | `start_step_floor`, `turn_input_step` | — |
| 작업 시작 멘트 | `session_reply` | `start_preview` | — |
| 세션 목록 | `SessionList`, 신호 `pin_toggled`·`acknowledged` / `qt.session_list` | — | — |
| 세션 상태 점 | `SessionDots`, `SessionDot` / `qt.session_dot` | — | — |
| 세션의 부모 관계 | `session_tree` | `subagent_parent` (Claude·Codex), `parent_id` (Antigravity) | — |
| Claude에서 별도로 연 서브 세션 | is_subsession | 대화 기록의 derived-from / launch | — |
| Claude 내부 서브 에이전트 | `ClaudeInternalAgent`, `is_internal` | `subagents/agent-*.meta.json`, `subagents/agent-*.jsonl` | — |
| Antigravity 세션 기록 출처 | `summary_source` | `antigravity-status.json` | — |
| 세션 폴더 상태 요약·완료 묶음 | `monitor_session_folders` | — | — |
| 사용량 카드 | `UsagePanel` / `qt.usage_panel` | — | — |
| 섹션 머리글 | `SectionHeader` / `qt.section_header` | — | — |
| 트레이·메뉴 막대 아이콘 | `MonitorTray` / `qt.tray` | — | — |
| 창 틀과 창 배치 | `WindowFrame`, 신호 `placed` / `qt.window_frame` | `window_x`, `window_y`, `window_width`, `window_height` | — |
| 창 높이 자동 조절 | `uses_automatic_height` | `window_auto_height` | — |
| 모니터 앱 패키지 | `monitor_app` | — | — |
| 메인 창 | `MainWindow`, 신호 `language_changed` / `qt.main_window` | — | — |
| 툴바 제목 (창 너비에 맞춰 줄이는 앱 이름) | `ToolbarTitle` / `qt.main_window` | — | — |
| 옵션 창 (표시 설정·표시 항목·알람) | `OptionsWindow`, 신호 `previewed`·`saved`·`sound_preview`, 종료 알림 `abandon` / `qt.options_window` | `settings.json` | — |
| 잔여 한도 경고 기준 | `quota_warning_percent` / `monitor_preferences` | `settings.json` | — |
| 알림음 (세션 완료·사용량 경고·사용량 초기화) | `play_alert_sound` / `completion_sound` | `sound_files` | — |
| 옵션 저장 | `save_display_options` / `display_options` | `settings.json`, Windows Startup 폴더의 앱 바로가기 | — |
| 표시 항목 | `show_claude_usage`, `show_claude_sessions`, `show_antigravity_sessions`, `show_gpt_usage`, `show_gpt_sessions` | `settings.json` | — |
| 연동 관리 | `IntegrationTab` / `qt.integration_tab` | — | — |
| 앱 데이터 경로 | `app_storage` | Windows `data/`, macOS `~/Library/Application Support/AI CLI Monitor/data/` | — |
| CLI 실행 경로 | `cli_discovery` | — | — |
| 백그라운드 상태 읽기 | `BackgroundStatusRead` / `background_status_read` | — | — |
| Windows 시작프로그램 바로가기 | `startup_shortcut` | Windows Startup 폴더의 앱 바로가기 | — |
| 배포본 제3자 고지 | `third_party_notice_files`, `check_third_party_notices` | `licenses/qt/third-party/`, `licenses/openssl/` | — |
| 앱 버전 | `read_app_version` | `VERSION` | — |
| Windows 설치 프로그램 | `windows_installer.iss` | — | — |
| Codex 갱신 작업 | `codex_refresh` | — | `account/rateLimits/read`, `thread/read` |
| 사용량 스냅샷 해석 | `parse_quota_snapshot` | — | — |
| 세션 표시 계산 | `session_display` | — | — |
| 사용량 표시 계산 | `usage_display` | — | — |
| 통합 창·AI별 분리 창 | window_mode / qt.monitor_window_views | settings.json의 window_mode | — |
| 분리 창 붙이기·떼기 | window_docking / qt.window_dock_controller | settings.json의 split_window_rectangles, split_window_links | — |
| 창 위치·크기 계산 | `window_geometry` (`initial_geometry`, `nearest_work_area`, `fit_height`) | `window_x`, `window_y`, `window_width`, `window_height` | — |
| AI 앱 전환 확인 | `ServiceFocus`, `focused_service` / `service_focus` | — | — |
| 운영체제 연동 | `os_integration` | — | — |
| 중복 실행 잠금 | `InstanceLock`, `instance_name` / `windows_instance`, `macos_instance` | Windows 뮤텍스 `Local\AiCliMonitorTray-…`와 이벤트 `Local\AiCliMonitorTray-…-Show`, macOS `menubar-app.lock`·`menubar-demo.lock` | — |
| AI 앱 전환 감지 | `AppSwitchWatch` / `windows_app_switch`, `macos_app_switch` | — | — |
| Windows 제목 표시줄 색 | `paint_caption` / `windows_caption` | — | — |
| Windows 항상 위 순서 복원 | `restore_topmost` / `windows_topmost` | — | — |
| 모니터 화면 | `monitor_app.qt` | — | — |
| Qt 앱 실행 | `run_app` / `qt.app` | — | — |
| 운영체제 요청 전달 (Qt 스레드로) | `SystemRequests` / `qt.app` | — | — |
| 테마 스타일 | `stylesheet`, 옵션 창의 `options_stylesheet`·`options_palette`, 역할 표지 `role_label`·`set_look` / `qt.theme` | `settings.json`의 `theme`, `text_scale` | — |

## 쓰지 않는 이름

바꾼 이름의 옛 이름을 적으면 커밋 전 검사가 코드·문서에서 옛 이름을 찾아 막는다. 두 열은 백틱으로 감싼다.

| 옛 이름 | 새 이름 | 적용 대상 |
| --- | --- | --- |
| `_parse_limits` | `parse_quota_snapshot` | 사용량 스냅샷 해석 |
| `focused_provider` | `focused_service` | AI 앱 전환 확인 |
| `_is_codex_path` | `focused_service` | AI 앱 전환 확인 |
| `FOCUS_PROVIDERS` | `MACOS_SERVICES` | AI 앱 전환 확인 |
| `reopenMonitor_` | `showRequested_` | 중복 실행 잠금 |
| `_session_parent` | `read_transcript_parent` | Claude 대화 기록의 부모 연결 |
| `_transcript_state` | `read_transcript_state` | Claude 대화 기록 읽기 |
| `_interrupted_at` | `transcript_interruption_at` | Claude 대화 기록의 중단 확인 |
| `LOW_QUOTA_PERCENT` | `DEFAULT_QUOTA_WARNING_PERCENT` | 잔여 한도 기본 경고 기준 |
| `play_completion_sound` | `play_alert_sound` | 알림음 재생 |
