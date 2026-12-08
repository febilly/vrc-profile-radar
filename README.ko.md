<p align="center">
  <a href="./README.md">English</a> · <a href="./README.zh.md">中文</a> · <a href="./README.ja.md">日本語</a> · <strong>한국어</strong>
</p>

# VRC 소셜 어시스턴트 (VRC Social Assistant)

VRChat 플레이어를 위한 데스크톱 소셜 보조 도구입니다(**패킷 스니핑이나 메모리 변조 없이**, VRChat 공식 로그·OSCQuery·공식 Web API만 사용합니다):

1. **레이더 (프로필 레이더)**: VRChat 인스턴스 입장 시 방 안 플레이어의 프로필(자기소개, 외부 링크, 사용 언어, 트러스트 등급, 공통 친구, 만남 횟수 등)을 자동 스캔하여 설정한 규칙과 플러그인에 일치하는 플레이어를 **다크 미니 오버레이**에 표시합니다.
2. **상태 전환 및 알림 (자동 상태등 & 발화 알림)**: OSCQuery로 마이크 발화, 음소거(MuteSelf), AFK 상태를 감지하고 방 인원, 방 안 친구 수, 레이더 일치 현황과 결합해 VRChat 상태등과 상태 메시지를 자동 전환합니다(예: *여유로울 때는 `join me`, 대화 중일 때는 `ask me`로 자동 전환*). 또한 오래 말하지 않거나 혼자 인스턴스에 있을 때 오버레이 하단 강조 표시와 알림음으로 알려줍니다.

> **안전한 기본값**: 첫 실행 시 의도치 않게 상태가 바뀌지 않도록 **「상태 자동 전환」은 기본적으로 꺼져 있습니다**(「상태 전환」 탭에서 직접 활성화). 알림 기능은 기본으로 켜져 있습니다.

로그 파싱 형식은 [VRCX](https://github.com/vrcx-team/VRCX)(`Dotnet/LogWatcher.cs`)를 참고했습니다.

<p align="center">
  <img src="./docs/images/screenshot-ko.png" alt="VRC 소셜 어시스턴트 (한국어 UI)" width="820" />
</p>

## 화면 구성

- **오버레이 (인게임 HUD)**: 테두리 없는 다크 미니 창으로 내용에 맞춰 크기가 자동 조절됩니다:
  - **상단 타이틀바**: 드래그 이동, `–` 클릭 시 현재 상태등 색상의 얇은 바 형태로 접기, `⚙` 클릭 시 메인 창 열기.
  - **레이더 일치 목록** (「레이더 설정」에서 레이더를 끄면 숨김): 아바타 + 닉네임 + 컬러 규칙 태그(마우스를 올리면 일치 사유, 클릭하면 자기소개·언어·만남 횟수·공통 친구 상세 표시).
  - **하단 상태/알림 바** (자동 전환과 알림을 모두 끄면 자동 숨김): 현재 상태등 색상과 규칙 문구를 표시하며, **알림이 울리면 30초간 주황색으로 강조 점멸**합니다. 클릭하면 해당 탭으로 바로 이동합니다.
  - **우클릭 메뉴**: 메인 창 열기 / 접기·펼치기 / 자동 전환 30분 일시정지 / 재개 / 항상 위 / 투명도(100%~70%) / 종료.
- **메인 창 (설정 화면)**: **메인 창을 닫으면 프로그램 전체가 종료됩니다**. 모든 변경 사항은 저장 버튼 없이 **즉시 적용 및 자동 저장**됩니다:
  - **레이더**: `규칙`(시각적 규칙 편집기 및 실시간 태그 미리보기), `인스턴스`(현재 방 전체 플레이어·상태·만남 횟수), `플러그인`(내장/외부 플러그인 관리), `레이더 설정`(레이더 스위치, LLM API, 요청 속도, 캐시 비우기, 규칙 가져오기/내보내기).
  - **상태 전환**: 상단 실시간 상태 패널(상태등, 일치 규칙, 유지 남은 시간, VRChat/OSC/음성 감지/Cookie 표시등, 일시정지/재개, 자동 전환 스위치, 최소 전환 간격)과 하단 `상태 규칙` · `전환 기록`(최근 50건) 탭.
  - **알림**: 독립된 최상위 탭에서 알림 전체 스위치, 센서 상태 표시줄, 알림 규칙 목록, 실시간 조건 평가를 한눈에 관리합니다.
  - **프로필**: 여러 규칙 세트(레이더 / 상태 전환 / 알림)를 저장하고 전환할 수 있으며, Cookie·오버레이 외관·LLM 설정에는 영향을 주지 않습니다.
  - **일반 설정**: VRChat Cookie(테스트 버튼 포함), 오버레이 외관(투명도/아바타/항상 위/열당 최대 줄 수/태그 줄 수), OSC 음성 임계값, 데이터 폴더 열기 및 즉시 백업.
  - **다국어 전환**: 상단 탭 줄 맨 오른쪽의 지구본 아이콘 + 언어 드롭다운으로 **English / 中文 / 日本語 / 한국어**를 즉시 전환할 수 있습니다. 최초 실행 시 운영체제 표시 언어를 자동 감지하며(미지원 언어는 영어 기본값), 해당 언어로 기본 내장 규칙을 초기화합니다. 이후 언어를 변경해도 이미 저장된 규칙 내용은 덮어쓰지 않습니다.

**고해상도(HiDPI) 지원**: Windows Per-Monitor DPI를 자동 인식하여 고해상도 화면에서도 선명하게 렌더링됩니다.

## 동작 원리

```
VRChat 로그 파일 ──► LogTailer (스레드) ──► Matcher (스레드) ──┬─► 오버레이 (레이더 일치)
                                                               │
VRChat OSCQuery  ──► PresenceOSC        ──► PresenceEngine   ──┴─► 오버레이 하단 바 / VRChat API
```

1. **레이더 파이프라인**: VRChat 신/구 로그 폴더(`%USERPROFILE%\AppData\LocalLow\VRChat\VRChat\output_log_*.txt` 및 `Output Log\`)를 자동 탐지하고 `/profile/{userId}`로 프로필을 조회합니다(기본 제한 초당 8회, 프로필 캐시 4시간, LLM 결과는 `규칙+uid+자기소개 해시` 기준 캐싱).
2. **OSCQuery 음성 및 상태 감지 (Yakutan 등과 공존 가능)**:
   - `vrchat_oscquery` + `zeroconf`로 독립 서비스 `VRCSocialAssistant`를 등록하며 **UDP 9001 포트를 직접 점유하지 않으므로** 다른 OSCQuery 프로그램과 충돌 없이 함께 실행됩니다.
   - `/avatar/parameters/Voice`, `/avatar/parameters/MuteSelf`, `/avatar/parameters/AFK` 파라미터를 수신합니다.
   - **사전 조건**: VRChat 게임 내 액션 메뉴(`Action Menu → Options → OSC`)에서 **Enabled**를 켜 두어야 합니다.
3. **오작동 방지 및 수동 변경 보호**:
   - **유지 시간(`hold_seconds`)**: 예) 「대화 중」은 기본 60초 유지되며, 위쪽에 있는 더 높은 우선순위 규칙(AFK 등)만 즉시 선점할 수 있습니다.
   - **최소 전환 간격**: 기본 60초 간격으로 `PUT /users/{userId}`를 호출하며, 상태 메시지는 VRChat 최대 길이인 32자로 자동 절단됩니다.
   - **수동 변경 감지**: 전환 직전 및 약 2분마다 `GET /auth/user`를 확인하여 게임이나 웹에서 직접 상태를 변경한 경우 자동 전환을 즉시 일시정지합니다.

## 레이더 규칙 유형 (6종 + 플러그인)

| 유형 | 주요 항목 | 설명 |
| --- | --- | --- |
| 키워드 | `keywords`, `mode`, `fields` | 하나 이상 일치 / 모두 일치(대소문자 무시). 자기소개·링크·닉네임·대명사·상태 메시지·태그 지원 |
| 정규식 | `pattern`, `fields` | 대소문자 무시 정규식 매칭 및 실시간 테스트 입력 지원 |
| 언어 | `languages`, `mode` | 프로필 설정 언어로 필터링(하나 이상 / 모두 일치). `GET /api/1/config`에서 최신 언어 목록 동기화 |
| AI 판단 | `prompt` | OpenAI 호환 LLM에 자연어 조건으로 프로필 판별 요청 |
| 제외 | `exclude_self`, `exclude_friends`, `users` | 일치하는 플레이어를 오버레이 결과에서 제외(플레이어 검색 추가 지원) |
| 공통 친구 | `operator`, `count`, `limit_users` | 공통 친구 수 기준 필터링(24시간 캐시). 규칙 이름에 `{count}` 자리표시자 지원 |

## 상태 전환 / 알림 조건 (14종 내장)

한 규칙 안의 모든 조건이 **모두 충족**될 때 일치합니다:

- **음성**: 침묵 시간(분) / 최근 N분 누적 발화 시간(초)
- **게임**: AFK 상태 / 게임 내 음소거(MuteSelf) / OSC 온라인
- **방**: 방 인원 / 인스턴스 유형 / 월드 이름 포함 키워드 / 현재 방 체류 시간(분)
- **친구**: 방 안 친구 수 / 특정 플레이어 동석 여부(검색 추가)
- **레이더 연동**: 레이더 일치 인원(전체 또는 특정 규칙)
- **시간**: 시간대(자정 걸침 `22:00 ~ 06:00` 지원) / 요일

**텍스트 자리표시자**: `{idle_min}`, `{players}`, `{friends}`, `{rule}`, `{radar_matches}`.

## 설치 및 실행

```bash
pip install -r requirements.txt   # requests + Pillow + python-osc + zeroconf + vrchat_oscquery
python main.py                    # 오버레이 + 메인 창
python main.py --demo             # 데모 모드 (가상 데이터, Cookie/VRChat 불필요)
python main.py --console          # 콘솔 모드
python main.py --check            # 오프라인 자가 점검 테스트
python main.py --clear-llm-cache  # LLM 캐시 초기화
```

오버레이가 게임 위에 표시되도록 VRChat은 **테두리 없는 창 모드(Borderless Windowed)**로 실행하는 것을 권장합니다.

## 설정 및 Cookie 입력

- 기본 데이터 경로: `%LOCALAPPDATA%\VRCSocialAssistant\` (`config.json`, `cache.db`, 아바타 캐시, `backups/`).
- **자동 백업 및 복구**: 저장할 때마다 `backups/config-latest.json`과 최근 7일 일별 스냅샷을 유지하며, 파일 손상이나 삭제 시 자동 복구합니다.
- **Cookie 설정**: 브라우저에서 [vrchat.com](https://vrchat.com)에 로그인한 뒤 `F12 → Application → Cookies → https://vrchat.com`에서 `auth`(필수)와 `twoFactorAuth`(2단계 인증 사용 시)를 복사해 「일반 설정」에 입력하고 「Cookie 테스트」를 클릭하세요. **Cookie는 계정 인증 정보와 동일하므로 절대 타인과 공유하지 마세요.**

## 개발 및 다국어 검증 훅

커밋 전 `locales/{en,zh,ja,ko}.json`의 4개 언어 키 누락, 자리표시자 불일치, 코드 내 `t("...")` 호출을 자동 검사하는 Git `pre-commit` 훅이 포함되어 있습니다:

```bash
git config core.hooksPath .githooks
python scripts/check_i18n.py
```

## 참고 사항

- 개인 학습 및 사용 목적의 도구입니다. VRChat API 사용 시 [VRChat 이용약관](https://hello.vrchat.com/)을 준수해 주세요.
- 일치 결과는 로컬 오버레이에만 표시되며 다른 플레이어에게 메시지를 전송하지 않습니다.
