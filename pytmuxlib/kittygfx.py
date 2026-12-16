"""kitty 그래픽 프로토콜 엔진 — 서버 쪽(pytmux-793 S1 · 와이어 0).

스펙: https://sw.kovidgoyal.net/kitty/graphics-protocol/ — 앱은 APC ``ESC _ G <키>;<본문> ESC \\``
로 그림을 보낸다. 이 모듈은 **APC 본문 한 개**(``G`` 다음부터 ST 앞까지)를 받아 해석한다:
키 파싱 · ``m=1`` 청크 조립 · base64 / ``o=z`` 디코드 · 포맷 검증 · 저장 · 배치 · 삭제 · 질의 응답.
파서(vtparse)와 패널(model.Pane)은 이것을 **부르기만** 한다 — 상태는 전부 여기 산다.

설계 SSOT = 트래커 `pytmux-793` 댓글(§3 원칙 · §5 S1). 이 파일이 지키는 것:

⛔ **전송 매체는 직접(``t=d``)만 받는다.** ``t=f``(파일) · ``t=t``(임시 파일) · ``t=s``(공유메모리)는
   본문이 **서버 쪽 경로**다 — 그것을 열면 «패널 출력(= 원격 셸·``cat`` 한 파일·남이 만든 글)이
   서버의 파일을 읽게 하는» 통로가 된다(pytmux-22 와 같은 논리). 그래서 이 모듈은 **파일 시스템을
   아예 안 만진다** — ``open``·``os`` 를 import 하지도 않는다. 시험이 그것을 재는 대조군을 갖는다.

⛔ **상한 안에서만 디코드한다**(서버는 단일 스레드 asyncio 루프다). 픽셀 ``MAX_SIDE``² ·
   그림 한 장 ``MAX_IMAGE_BYTES`` · 패널 ``MAX_PANE_BYTES``(넘치면 LRU 축출) · 전체
   ``MAX_TOTAL_BYTES``(공유 예산 — 넘치면 거절) · 패널당 그림 ``MAX_IMAGES`` · 화면당 배치
   ``MAX_PLACEMENTS``. ``o=z`` 압축은 ``max_length`` 로 **기대 크기+1 까지만** 푼다(압축 폭탄).

★ **정지 PNG**는 시그니처 · 청크 구조 · CRC · IHDR · IDAT · IEND를 검증하고,
   IHDR 크기 상한을 확인한 뒤 원본 PNG를 클라에 보낸다.

★ **배치 앵커 = 스크롤 카운터**(설계 §3-1). 배치는 «화면 몇째 줄» 이 아니라
   ``abs_row = <그때까지 그 화면이 위로 스크롤한 줄 수> + <커서 y>`` 로 저장한다. 화면이 n 줄
   스크롤하면 카운터가 n 늘고 배치의 화면 줄(``abs_row - scrolled``)이 저절로 n 줄 올라간다 —
   배치를 하나하나 고칠 필요가 없다. 스크롤백 보관 한도(``history_len``) 밖으로 밀려난 배치는
   ``prune`` 이 해제한다. 카운터는 **단조 증가**이므로 스크롤백이 잘려도(deque maxlen) 안 어긋난다.

★ **alt 화면은 따로 산다**(kitty 의 main/alt 그래픽 매니저와 같다): 그림과 배치가 화면별로
   있고, alt 를 떠나면 alt 쪽은 통째로 버린다.

★ **질의 정직**(설계 §3-9): 그림을 그릴 클라가 없으면(``display_ok()`` 가 거짓 — S1 에서는
   와이어가 없으므로 늘 거짓) ``a=q`` 에 ``ENOTSUP`` 으로, 화면에 놓는 동작(``a=T``/``a=p``)에도
   ``ENOTSUP`` 으로 답한다. 앱이 «지원한다» 고 믿고 아무도 안 그리는 유령 그림을 막는다. 저장만
   하는 ``a=t`` 는 실제로 저장됐으므로 ``OK`` 다. 응답은 ``reply`` 콜백(= 패널 pty 입력 ·
   ``Pane._reply_to_child`` — Windows 는 거기서 막힌다)으로 나가고, 스펙대로 ``i``/``I`` 가 있을
   때만 · ``q`` 가 허락할 때만 보낸다. 응답 바이트는 **우리가 만든 고정 형식**(숫자 id + 고정
   오류 문구)이다 — 앱이 보낸 글을 되돌려 보내지 않는다(개행 없음 → 셸 주입 불가).

S2(와이어 · pytmux-793): ``wire_placements``·``image_by_hash`` 를 서버(``serverio``)가 불러
``img-put``/``img-place``/``img-data`` 로 나른다. ``display_ok`` 는 이제 «``img`` 를 광고한 클라가
붙어 있나» 다(``Pane.gfx_display_ok`` ← 서버가 꽂는다).

★ **셀 픽셀 크기**(S2 나머지): ``cell_px()`` 가 그 패널의 지금 셀 크기(장치 픽셀)를 준다 —
   GUI 클라가 ``hello``/``resize`` 의 ``cw``·``ch`` 로 알린 값(``Pane.cell_px`` ← 서버가 세션의
   «기준 클라» 값을 꽂는다). 아무도 안 알렸으면 ``DEFAULT_CELL_PX`` 다. ``c``/``r`` 이 없는 배치의
   셀 수가 이 값으로 셈해진다.

★ **재시작 영속**(S3 · 설계 §3-6 의 «2단계»를 당겼다): 세션유지 재시작(``restart-all``)은
   ``export_state``/``restore_state`` 로 그림 **바이트까지** 상태 파일에 싣는다. 결정과 그 상한:
   · 서버 전체 ``PERSIST_MAX_BYTES``(16MiB · 원시 바이트 — base64 로 파일은 ~21MiB)까지,
     **최근에 쓴 그림부터** 싣는다. 넘치는 그림과 그 배치는 재시작 뒤 **사라진다**(평소 상한
     ``MAX_TOTAL_BYTES`` 256MiB 를 다 싣지 않는 까닭: 상태 파일은 ``json.dump`` 한 방이고 재시작
     창 안에서 쓰고 읽는다 — 그 창이 길어지면 셸 출력이 그동안 쌓인다).
   · 배치 줄은 화면 기준(``srow``)으로 싣는다 — 복원이 스크롤백+화면 글을 같은 줄 수로 다시
     피드하므로 같은 글 옆에 다시 선다. 청크 조립 중인 전송(``pending``)은 싣지 않는다(앱은 그
     전송이 끝났다는 답을 못 받았다 — 다시 보낸다).
   · 복원 값은 평소 저장 경로와 **같은 상한·검증**을 다시 지난다(상태 파일 변조 심층방어).

★ **sixel 도 이 엔진에 산다**(S4): ``sixelgfx`` 가 DCS ``q`` 를 RGBA 로 풀고 ``put_sixel`` 이 같은
   저장소·배치 목록에 넣는다 — 그래서 와이어·원격·영속·GUI 는 kitty 그림과 한 길이다.

★ **유니코드 플레이스홀더**(``U=1`` · 후속): ``U=1`` 배치는 화면에 직접 서지 않는 **가상 배치**
   (``_Layer.virtual`` — 커서도 안 옮긴다)로만 남는다. 그림이 서는 자리는 앱이 찍은 ``U+10EEEE`` 글자
   셀이고, 서버가 그 셀들을 읽어 보통 배치로 바꿔 와이어에 싣는다(``wire_placeholders`` ·
   해석 규칙과 «왜 서버인가» = ``kittyplaceholder`` 머리말). 가상 배치는 화면 자리가 없으므로
   자리로 지우는 삭제(``d=a/c/p/x/y/z``)·ED·스크롤백 밀려남에 안 지워지고 id 로 지우는 삭제
   (``d=i/n/r``)와 그림 해제로만 사라진다(kitty 와 같다).

★ **sixel 은 글이 덮으면 지운다**(tmux ``image_check_area`` · 후속): kitty 배치는 글을 덮어써도
   남지만(위 원칙), sixel 은 «화면에 그린 픽셀» 이라 그 칸에 글·지우기가 오면 그 배치를 통째로
   버린다(``clear_sixel_area`` ← ``Pane._gfx_overwrite``). 그래서 sixel 뒤 커서는 tmux 처럼 **그림
   아래 줄 · 0열**로 간다(``Pane._on_sixel``) — 그림의 마지막 줄에 서면 다음 프롬프트가 그림을 지운다.

★ **역스크롤**(RI·SD · 후속): 스크롤 카운터는 단조 증가라 내려가는 스크롤은 카운터로 못 나타낸다 —
   영역 안에 앵커가 있는 배치의 ``abs_row`` 를 직접 내리고, 영역 아래로 나간 배치는 버린다
   (``scroll_down``).

★ **IL/DL·ICH/DCH**(후속 2회차): IL 은 «커서 줄 ~ 영역 바닥» 의 역스크롤이라 ``scroll_down`` 을,
   DL 은 같은 범위의 위로 밀기라 ``scroll_up_region`` 을 탄다(카운터는 안 는다 — 스크롤백에 안
   들어간다). 영역을 떠난 배치는 버린다. ICH/DCH 는 tmux 처럼 **커서 줄 전체**를 덮인 것으로 보아
   그 줄에 걸친 **sixel** 만 지운다(tmux ``screen_write_insertcharacter``/``deletecharacter`` 의
   ``image_redraw_area(ctx, 0, s->cy, screen_size_x(s), 1)``). kitty 배치는 그대로다 — kitty 스펙
   «Interaction with other terminal actions» 는 글을 지우는 명령이 그림에 영향을 주지 않는다고
   하고 글자 삽입/삭제는 따로 말하지 않는다. kitty 소스도 같다(``screen.c`` 의
   ``insert_characters``·``remove_characters`` 는 ``grman_*`` 를 안 부른다).
   ⚠ IL/DL 의 «옮긴다» 는 우리 선택이다(설계 지시 — RI/SD 와 한 규칙): kitty 는 IL/DL 에 배치를
   **안 옮긴다**(``screen_insert_lines``/``screen_delete_lines_impl`` 는 ``screen_dirty_line_graphics``
   만 부른다 — 플레이스홀더 칸 그림을 다시 셀 뿐이고, 그 칸은 글과 함께 움직이므로 우리의 «글을
   따라간다» 와 같은 결과다). tmux 는 ``[cy, rlower]`` 에 걸친 그림을 지운다(``image_redraw_area``).
   ★ **sixel 은 글이 갈라지면 지운다**(후속 3회차): 밀리는 범위 ``[top, bottom]`` 에 걸치되 그 안에
   통째로 들지 않는 sixel(앵커가 범위 위 · 꼬리가 범위 밖 · 밀린 뒤 꼬리가 범위를 넘음)은 그 아래
   글의 일부만 움직이므로 «글이 덮었다» 와 같다고 보아 버린다(tmux 쪽 규칙). kitty 배치는 종전대로
   앵커만 본다.

★ **부분 영역 스크롤**(후속 4회차): 영역(DECSTBM)이 화면 전체가 아니면 LF·SU 가 카운터를 올려도
   영역 밖 줄은 안 움직인다 — 그래서 ``region_scroll_up`` 이 영역 밖 앵커를 되돌려 세우고, 영역 위로
   나간 배치는 버린다(kitty 의 margins 스크롤 규칙 · 영역 top 이 0 이면 스크롤백과 이어지므로 그대로
   스크롤백으로 간다). sixel 은 위와 같은 «갈라지면 지운다» 다.

★ **상대 배치**(``P``/``Q``/``H``/``V`` · 후속 4회차 · 스펙 «Relative placements» · kitty
   ``graphics.c`` 와 대조): ``a=p``/``a=T`` 에 ``P=<부모 그림>``(``Q=<부모 배치>``)가 있으면 그 배치는
   **자기 자리를 갖지 않는다** — 자리는 언제나 «부모 자리 + (``H``, ``V``) 칸» 이고 부모가 움직이면
   (스크롤·IL/DL·다시 놓기) 함께 움직인다. 그래서 위치를 읽는 곳(와이어·자리로 지우기·ED)은 전부
   ``_anchor`` 로 사슬을 풀어 읽고, 배치를 옮기는 곳(``_shift_region``·``region_scroll_up``·``prune``)은
   상대 배치를 **건너뛴다**. 규칙:
   · 부모는 **만든 순간의 배치에 묶인다**(``uid`` — kitty 의 내부 ref id). ``Q`` 를 안 주면 그 그림의
     **가장 오래된** 배치다(kitty ``vt_first(refs_by_internal_id)``). 같은 ``(i, p)`` 다시 놓기는 같은
     ``uid`` 를 이어받으므로 자식이 따라온다.
   · 부모가 사라지면 자식도 사라지고, 그래서 배치가 하나도 안 남은 자식의 그림도 놓는다(스펙 —
     ``_sweep``). 사슬은 8 단까지(kitty ``PARENT_DEPTH_LIMIT``) — 넘으면 ``ETOODEEP``, 고리면
     ``ECYCLE``, 부모가 없으면 ``ENOPARENT``, 자기 자신이면 ``EINVAL``. sixel 그림은 부모가 못 된다
     (앱이 부를 id 가 없다 — ``ENOPARENT``).
   · 커서는 ``C`` 와 무관하게 **안 움직인다**(스펙). ``U=1`` 가상 배치는 상대가 될 수 없고(``EINVAL``)
     부모는 될 수 있다 — 그때 부모 자리는 그 가상 배치로 풀리는 플레이스홀더 칸들의 **최소 행·최소 열**
     이다(스펙). 그 칸은 와이어를 낼 때만 알므로 그런 자식은 ``wire_placeholders`` 가 함께 내고, 자리로
     지우기·ED·스크롤에는 (가상 배치처럼) 안 닿는다. ⚠ 최소값은 서버가 훑는 창(보이는 화면 ± 한 화면)
     안의 칸으로만 잰다.
   · ``H`` 가 음수라 화면 왼쪽 밖으로 나간 자식은 와이어에서 왼쪽을 잘라 낸다(``_clip_left`` —
     GUI 의 ``col`` 은 ``u16`` 이다).

★ **애니메이션**(``a=f``/``a=a``/``a=c`` · 후속 5회차 · 스펙 «Animation» · kitty ``graphics.c`` 와 대조):
   **서버가 프레임을 저장·합성하고, 와이어에는 «지금 프레임» 을 보통 그림처럼 싣는다**(설계 A).
   프레임마다 완성된 RGBA 한 장(``Image`` · 같은 id)이고 내용 해시도 따로라, 지금 프레임이 바뀌면
   배치의 ``hash`` 만 바뀐다 — ``img-put``/``img-place``/``img-get`` 와 GUI·원격 중계·접힘은 그대로
   탄다(정본 Textual 은 종전대로 광고 안 함 · 갈림 ⓑ). 왜 와이어에 프레임 목록을 싣는 설계(B)가
   아닌가: 와이어·GUI 그림 경로·원격 중계를 다 바꿔야 하고, 프레임 합성 규칙(기준 프레임·배경색·
   섞기)을 클라마다 한 벌씩 다시 짜야 한다. A 는 합성을 **요청 때 한 번**(``a=f``·``a=c``) 서버에서
   하고, 재생은 «보여 줄 프레임 번호를 바꾸기» 뿐이라 루프 부하가 배치 수에 비례한다.
   · 프레임 번호는 1 부터(1 = 뿌리 = 원래 그림 바이트). 2 번째부터는 ``Anim.frames`` 의 RGBA 다.
   · ``a=f``: 캔버스 = ``r=``(있는 프레임 고치기) · ``c=``(기준 프레임 복사) · 아니면 ``Y=`` 색 채움 →
     그 위에 데이터 사각형을 ``x``/``y`` 에 섞어 얹는다(``X=1`` 은 덮어쓰기 · 캔버스 밖은 잘림).
     ``r=`` 가 없는 번호면 새 프레임이다(kitty 가 끝으로 당긴다). ``z>0`` 간격 · ``z<0`` 간격 없는
     프레임(재생이 건너뜀) · ``z=0`` 은 없는 것(새 프레임은 ``DEFAULT_GAP``). 뿌리의 간격은 0 이다.
   · ``a=a``: ``s`` 상태(1 정지 · 2 로딩 · 3 재생) · ``v`` 반복(1 = 끝없음 · n = n-1 번) · ``r``+``z``
     간격 바꾸기 · ``c`` 지금 프레임. 없는 프레임 번호는 조용히 무시한다(kitty). 성공엔 답하지 않는다.
   · ``a=c``: ``r`` 원본 프레임의 (``X``,``Y``,``w``,``h``) 를 ``c`` 프레임의 (``x``,``y``)에 섞는다
     (``C=1`` 덮어쓰기). 없는 프레임 ``ENOENT`` · 사각형이 그림 밖 ``EINVAL`` · 같은 프레임에서
     겹침 ``EINVAL``.
   · 섞기는 스트레이트 알파 «over» 다(정수 반올림 — kitty 는 float · 끝자리 1 차이는 근사). 줄마다
     불투명 구간은 통째 복사 · 투명 구간은 건너뛰기(``_RUN`` 정규식) · 반투명 픽셀만 하나씩 센다 —
     GIF 프레임(알파 0/255)은 픽셀 루프를 안 탄다.
   · 상한: 그림당 ``MAX_FRAMES`` · 프레임 바이트는 패널/전체 예산에 든다(넘치면 다른 그림을 LRU 로
     비우고, 그래도 안 되면 ``ENOSPC``) · 명령 하나의 반투명 픽셀 ``MAX_BLEND_PIXELS``(넘으면
     ``EFBIG`` — 4096² 반투명 한 장을 섞으면 루프가 수 초 멈춘다).
   · PNG 프레임과 픽셀이 필요한 PNG 뿌리는 그때 RGBA로 푼다. 디코드 크기와
     느린 필터 작업량 상한을 넘으면 ``EFBIG``로 거절한다.
   · 재시작 영속(후속 6회차): 프레임·간격·재생 상태를 함께 싣는다 — 프레임까지(``held``) 서버 전체
     ``PERSIST_MAX_BYTES`` 에 들 때만이고, 안 들면 종전처럼 뿌리 프레임만 싣는다. 복원은 ``a=f`` 와 같은
     상한을 다시 재고(틀리면 뿌리만 산다) 재생 중이던 그림은 서버가 패널을 다시 붙일 때 시계에 오른다.

★ **자동 재생**(``s=3`` 재생 · ``s=2`` 로딩 · 후속 6회차 · kitty ``scan_active_animations`` 와 대조):
   서버에 시계가 **하나**(``AnimTimer`` · 타이머 핸들 하나)다. 패널은 APC 를 받을 때 그 엔진에
   애니메이션이 있으면 시계를 깨운다(``Pane.gfx_anim_wake`` ← 서버가 꽂는다). 시계는 깰 때마다
   보이는 패널의 ``anim_step`` 을 불러 차례가 온 그림을 **한 프레임** 넘기고(간격 0 프레임은 건너뜀 ·
   끝에서 처음으로 갈 때 로딩이면 마지막 프레임에서 기다림 · 재생이면 반복 수를 세어 ``v`` 를 다 돌면
   멈춤), 가장 이른 다음 차례에 다시 깬다. 프레임이 바뀌면 와이어의 ``hash`` 만 바뀐다 — 서버
   flush 는 패널이 dirty 하지 않아도 매 틱 배치를 견주므로(``_append_img_frames``) 패널을 dirty 로
   만들지 않는다(그러면 바뀌지 않은 글 줄까지 다시 렌더한다). 화면에 닿는 정밀도는 flush 박자(30Hz)다.
   · 상한(단일 스레드 루프): 간격 하한 ``MIN_ANIM_GAP``(그보다 짧은 간격은 느리게 돈다 — kitty 도
     그리기 박자보다 빨리 못 넘긴다) · 한 번에 넘기는 그림 ``MAX_LIVE_ANIMS``(서버 전체).
   · 안 그려지는 그림은 안 넘긴다(kitty ``is_drawn``): 배치 없는 그림 · 지금 안 보이는 층 · 그림을
     그릴 클라(``img`` 광고)가 보고 있지 않은 패널(뒷탭 등 — ``ANIM_IDLE_POLL`` 마다 다시 본다).
   · 해제: 패널이 트리에서 사라지거나 엔진이 없어지거나 더 돌릴 그림이 없으면 시계가 그 패널을
     놓고, 빈 시계는 타이머를 안 건다.
   ⚠ 로딩이 마지막 프레임에서 멈춘 그림·멈춘(``s=1``) 그림은 시계를 붙잡지 않는다 — 다시 깨우는
     것은 앱의 다음 APC(새 프레임 ``a=f`` · ``a=a``)다.

★ **프레임 지우기**(``a=d,d=f``/``d=F`` · 후속 7회차 · kitty ``graphics.c`` 의
   ``handle_delete_frame_command`` 와 대조 — 스펙 표는 «Delete animation frames» 한 줄뿐이라 규칙은
   소스가 정본이다): ``i``/``I`` 그림의 ``r`` 번 프레임을 지운다.
   · 번호 = ``min(프레임 수, r)`` · ``r`` 이 없거나 0 이면 **1 번(뿌리)**(kitty ``if (!frame_number)
     frame_number = 1``). 뿌리를 지우면 2 번이 새 뿌리가 된다(RGBA · 같은 id).
   · 프레임이 뿌리 하나뿐이면 ``d=f`` 는 아무것도 안 하고, ``d=F`` 는 **그림을 통째로** 지운다(배치·
     자식 상대 배치까지 — kitty ``remove_image``). 프레임이 둘 이상이면 ``f``/``F`` 는 같다.
   · 지금 프레임: 지운 번호보다 뒤면 하나 당기고, 지운 것이 지금 프레임이면(그 자리에 다음 프레임이
     온다) 또는 끝을 넘으면 마지막으로 당기고 그 프레임의 간격을 그 순간부터 다시 잰다(kitty
     ``update_current_frame`` 의 ``current_frame_shown_at = monotonic()``).
   · 응답은 없다 — kitty 는 삭제에 답하지 않고, 그림이 없거나 ``i``/``I`` 가 없으면 로그만 남긴다
     (``REPORT_ERROR``). sixel 그림은 앱이 부를 id 가 없으므로 없는 것으로 본다(``_anim_target`` 과 같다).
   · kitty 의 «지운 프레임에 기대는 프레임을 키프레임으로 올리기»(``promote_dependents_to_keyframes``)
     는 우리에게 없다 — 프레임이 늘 **완성된 RGBA 한 장**이라 다른 프레임에 기대지 않는다.

★ **기능 질의**(``a=q,e=<동작>`` · 후속 7회차 · 스펙 «Querying support for protocol features» ·
   kitty 0.50 · kitty ``supported_keys_for_query`` 와 대조): 질의에 실린 키 중 **기본값이 아니고 우리가
   그 동작에서 실제로 받는 값**만 ``e=`` 와 함께 되돌려 준다(``i=31,e=T,C=1,U=1;OK``). 모르는 동작이면
   ``e`` 없이 ``OK``(스펙 — «``e`` 가 없으면 그 동작은 미지원»). 본문은 안 읽고 그림·진행 중인 청크
   조립에 **손대지 않는다**(스펙 — 그래서 ``pending`` 검사보다 먼저 가른다). ``i`` 가 없으면 답하지
   않는다(kitty «Query graphics command without image id»). 그릴 클라가 없으면 보통 ``a=q`` 와 같이
   ``ENOTSUP``(★ 질의 정직). ``e`` 는 질의가 아닌 동작에서는 무시한다(kitty 도 ``is_query`` 일 때만 본다).
   «받는 값» 은 kitty 의 목록을 우리 구현으로 좁힌 것이다(``feature_keys``): 매체는 ``t=d`` 만 ·
   포맷은 8/16/24/32/100(``a=f`` 는 24/32) · 파일 매체용 ``S``/``O`` 없음 · 지우기는 아는 모드만.

★ **색인 포맷**(``f=8/16`` · kitty 0.50): 서버의 고정 팔레트로 RGB/RGBA 를 만들어 저장한다.
   확장한 바이트로 예산을 세고 색인 그림의 프레임 추가·합성은 ``EINVAL`` 로 거절한다.
   전송 때 색이 정해지므로 클라이언트가 테마를 바꿔도 픽셀은 그대로다.
"""
from __future__ import annotations

import binascii
import hashlib
import re
import time
import weakref
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import pngdecode

# ── 상한 ────────────────────────────────────────────────────────────────────
MAX_APC_BODY = 1 << 20          # vtparse 가 APC 한 개 본문을 모으는 상한(넘으면 cut)
MAX_SIDE = pngdecode.MAX_SIDE                 # 그림 한 변 픽셀
MAX_IMAGE_BYTES = 64 << 20      # 그림 한 장(디코드 뒤 저장 바이트 — PNG 면 PNG 바이트)
MAX_PANE_BYTES = 64 << 20       # 패널 하나(main+alt) — 넘치면 LRU 로 축출
MAX_TOTAL_BYTES = 256 << 20     # 서버 전체(공유 예산) — 넘치면 거절
MAX_IMAGES = 256                # 패널당 그림 수(화면 합)
MAX_PLACEMENTS = 1024           # 화면당 배치 수 — 넘치면 가장 오래된 배치부터 버린다
MAX_CELLS = 1000                # 배치 한 개의 c/r 상한
# 청크 조립 중 모으는 base64 글의 상한 — 압축 안 한 최대 그림의 base64 길이.
MAX_ENCODED = (MAX_IMAGE_BYTES + 2) // 3 * 4
DEFAULT_CELL_PX = (10, 20)      # 셀 픽셀 크기를 알린 클라가 없을 때(단말 클라뿐일 때)
PERSIST_MAX_BYTES = 16 << 20    # 세션유지 재시작이 상태 파일에 싣는 그림 바이트(서버 전체 · S3)
MAX_REL_DEPTH = 8               # 상대 배치 사슬의 단 수(kitty ``PARENT_DEPTH_LIMIT``)
_MAX_WIRE_COL = 0xFFFF          # GUI 의 ``Placement.col`` 은 u16 이다(넘는 자리는 안 싣는다)
MAX_FRAMES = 512                # 그림 한 장의 애니메이션 프레임 수(뿌리 포함)
DEFAULT_GAP = 40                # 새 프레임의 간격(ms) — kitty ``DEFAULT_GAP``
MAX_BLEND_PIXELS = 1 << 20      # 명령 하나가 하나씩 섞는 반투명 픽셀 수(단일 스레드 루프 보호 · ``_blit``)
# 자동 재생(``AnimTimer`` · 모듈 docstring ★ 자동 재생) — 단일 스레드 루프를 묶는 상한.
MIN_ANIM_GAP = 20               # 프레임 간격 하한(ms) — 이보다 짧은 간격은 이 값으로 늘어난다(느리게 돈다)
MAX_LIVE_ANIMS = 32             # 시계 한 번이 넘기는 그림 수(서버 전체) — 넘는 그림은 그 차례에 멈춰 있다
ANIM_IDLE_POLL = 0.5            # 안 보이는 패널·차례를 못 받은 그림을 다시 보는 간격(초)

_BPP = {8: 1, 16: 2, 24: 3, 32: 4}
_INDEXED_TO_RAW = {8: 24, 16: 32}


def _indexed_tables() -> tuple:
    from .vtpalette import FG_BG_256

    # 서버의 SGR 색과 kitty 기본 특수색을 전송 시점의 RGB 로 고정한다.
    special = ("000000", "dddddd", "fffacd", "000000", "cccccc", "111111", "0087bd", "dddddd")
    colors = [bytes.fromhex(color) for color in (*FG_BG_256[:248], *special)]
    return tuple(bytes(channel) for channel in zip(*colors))


_INDEXED_TABLES = _indexed_tables()

_INT_KEYS = set("sSvOixyIpXYcrzCUmqwhHVPQ")    # 값이 정수인 키
_CHAR_KEYS = set("atodfe")                      # 값이 한 글자인 키(f 는 정수지만 아래서 처리 · e = 기능 질의)
_SIGNED_KEYS = set("zHV")                       # 부호 있는 32비트(z = 층 · H/V = 상대 배치 칸 오프셋)
_MAX_U32 = (1 << 32) - 1


class GfxError(Exception):
    """프로토콜 오류 — ``code`` 는 kitty 식 errno 이름, ``msg`` 는 **우리가 고정한** 문구."""

    def __init__(self, code: str, msg: str) -> None:
        super().__init__(f"{code}:{msg}")
        self.code = code
        self.msg = msg


class ByteBudget:
    """서버 전체가 나눠 쓰는 바이트 예산(모든 패널의 엔진이 같은 객체를 쥔다).

    쓴 양을 따로 세지 않고 **살아 있는 엔진들의 ``used`` 합**으로 잰다(약한 참조) — 패널이
    ``close`` 없이 사라져도(서버의 어느 정리 경로가 빠뜨려도) 예산이 새지 않는다. 패널 수는
    수십이라 합을 매번 내도 싸다."""

    def __init__(self, limit: int = MAX_TOTAL_BYTES) -> None:
        self.limit = limit
        self._engines: "weakref.WeakSet" = weakref.WeakSet()

    def register(self, engine) -> None:
        self._engines.add(engine)

    @property
    def used(self) -> int:
        return sum(e.used for e in list(self._engines))

    def allows(self, n: int) -> bool:
        return self.used + n <= self.limit


GLOBAL_BUDGET = ByteBudget()


@dataclass
class Image:
    id: int
    number: int          # I= (0 = 없음)
    fmt: int             # 24 / 32 / 100
    width: int
    height: int
    data: bytes          # 24/32 = 원시 픽셀 · 100 = PNG 파일 바이트 그대로
    # sixel 로 온 그림(S4 · ``put_sixel``) — 앱이 부를 id 가 없어 배치가 다 사라지면 쓰레기다.
    sixel: bool = False
    # 애니메이션(``a=f``/``a=a`` 를 한 번이라도 받은 그림) — 모듈 docstring ★ 애니메이션.
    anim: Optional["Anim"] = None
    indexed: bool = False   # RGB/RGBA 로 푼 색인 그림은 프레임을 받지 않는다.

    @property
    def nbytes(self) -> int:
        """이 한 장(와이어의 ``img-data`` 총량)의 바이트 — 프레임은 안 센다(``held`` 를 볼 것)."""
        return len(self.data)

    @property
    def held(self) -> int:
        """예산이 세는 바이트 — 뿌리 + 2 번째부터의 프레임."""
        a = self.anim
        return len(self.data) + (sum(f.nbytes for f in a.frames) if a is not None else 0)

    @property
    def shown(self) -> "Image":
        """지금 보이는 프레임(와이어가 싣는 그림) — 애니메이션이 아니거나 1 번이면 자기 자신."""
        a = self.anim
        if a is None or a.current <= 1:
            return self
        return a.frames[a.current - 2]

    @property
    def hash(self) -> str:
        """내용 해시(S2 와이어의 키) — 같은 그림은 패널·클라·재접속을 넘어 한 번만 나른다.
        포맷·크기도 섞는다(같은 바이트가 RGB 와 RGBA 로 다른 그림일 수 있다). 처음 물을 때
        한 번만 센다(그림은 바뀌지 않는다 — 같은 id 재전송은 새 Image 다)."""
        h = self.__dict__.get("_hash")
        if h is None:
            d = hashlib.sha256(b"%d:%d:%d:" % (self.fmt, self.width, self.height))
            d.update(self.data)
            h = self.__dict__["_hash"] = d.hexdigest()[:32]
        return h


@dataclass
class Anim:
    """그림 한 장의 애니메이션 상태(모듈 docstring ★ 애니메이션). 프레임 번호는 1 부터이고
    1 번 = 뿌리(``Image`` 자신)다."""
    # 2 번째부터의 프레임 — 각자 RGBA(``fmt=32``) 완성 한 장 · 뿌리와 같은 id·크기.
    frames: list = field(default_factory=list)
    # ``gaps[k-1]`` = k 번 프레임 간격(ms) · 0 = 간격 없는 프레임(재생이 건너뛴다). 뿌리는 0 으로 난다.
    gaps: list = field(default_factory=lambda: [0])
    current: int = 1         # 지금 보이는 프레임
    state: int = 0           # 0 = 아직 안 정함 · 1 정지 · 2 로딩 · 3 재생(``a=a,s=``)
    max_loops: int = 0       # 0 = 끝없음(``v=1``) · n = n 번(``v=n+1``)
    loop: int = 0            # 지금까지 돈 횟수(정지·상태 바꾸기가 0 으로)
    shown_at: float = 0.0    # 지금 프레임이 보이기 시작한 때(엔진 ``clock`` · kitty ``current_frame_shown_at``)

    @property
    def count(self) -> int:
        return 1 + len(self.frames)

    def running(self) -> bool:
        """자동 재생 대상인가(kitty ``image_is_animatable`` 에서 «그려졌나» 를 뺀 것) — 재생·로딩
        상태 · 프레임 둘 이상 · 간격 있는 프레임이 있다 · 반복 수를 다 안 돌았다."""
        return (self.state in (2, 3) and bool(self.frames)
                and not (self.max_loops and self.loop >= self.max_loops) and any(self.gaps))

    def advance(self) -> Optional[int]:
        """다음에 보일 프레임 번호(kitty ``scan_active_animations`` 의 do-while) — 간격 0 인 프레임은
        건너뛴다. 끝에서 처음으로 넘어갈 때: 로딩(``s=2``)이면 마지막 프레임에서 기다리고(None),
        재생이면 반복 수를 하나 올려 다 돌았으면 멈춘다(None). ``running()`` 이 참일 때만 부른다."""
        k, n = self.current, self.count
        for _ in range(n):
            nk = k % n + 1
            if nk == 1:
                if self.state == 2:
                    return None
                self.loop += 1
                if self.max_loops and self.loop >= self.max_loops:
                    return None
            k = nk
            if self.gaps[k - 1]:
                return k
        return None


def _gap_s(ms: int) -> float:
    """프레임 간격(ms) → 시계 초. 하한(``MIN_ANIM_GAP``)은 시계가 깨는 간격에 한 자리로 건다
    (``AnimTimer._fire``) — 깨지 않으면 넘기지도 않으므로 그것으로 넘기는 빈도도 묶인다."""
    return ms / 1000.0


# 반투명 섞기의 구간 — 불투명(0xFF) 줄기 · 반투명(1..254) 줄기. 투명(0)은 안 잡힌다(건너뜀).
_RUN = re.compile(rb"\xff+|[\x01-\xfe]+")


def _rgb_to_rgba(rgb: bytes) -> bytes:
    n = len(rgb) // 3
    out = bytearray(n * 4)
    out[0::4] = rgb[0::3]
    out[1::4] = rgb[1::3]
    out[2::4] = rgb[2::3]
    out[3::4] = b"\xff" * n
    return bytes(out)


def _fill(w: int, h: int, rgba: int) -> bytearray:
    """``Y=`` 배경(32비트 ``0xRRGGBBAA``)으로 채운 캔버스."""
    return bytearray(rgba.to_bytes(4, "big") * (w * h))


def _blit(dst: bytearray, dw: int, dh: int, src: bytes, sw: int, sbpp: int,
          sx: int, sy: int, dx: int, dy: int, w: int, h: int, blend: bool) -> None:
    """``src``(폭 ``sw`` · 픽셀당 ``sbpp`` 바이트)의 사각형 (``sx``,``sy``,``w``,``h``)를 RGBA 캔버스
    ``dst``(``dw``×``dh``)의 (``dx``,``dy``)에 얹는다. 캔버스 밖은 잘린다. 원본 사각형은 원본 안이라고
    부르는 쪽이 보장한다. ``blend`` 면 스트레이트 알파 over(모듈 docstring ★ 애니메이션)."""
    w = min(w, dw - dx)
    h = min(h, dh - dy)
    if w <= 0 or h <= 0:
        return
    opaque = sbpp == 3 or not blend
    full = b"\xff" * w
    n = w * 4
    if not opaque:
        # 반투명 픽셀은 파이썬 루프로 하나씩 센다(이 상자 실측 ≈ 0.5µs/픽셀) — 서버는 단일 스레드
        # 루프이므로 그 수를 **쓰기 전에** 세어 ``MAX_BLEND_PIXELS`` 를 넘으면 거절한다(캔버스 불변).
        semi = 0
        for j in range(h):
            so = ((sy + j) * sw + sx) * 4
            alpha = src[so + 3:so + n:4]
            semi += w - alpha.count(0xFF) - alpha.count(0)
        if semi > MAX_BLEND_PIXELS:
            raise GfxError("EFBIG", "too many translucent pixels to blend")
    for j in range(h):
        so = ((sy + j) * sw + sx) * sbpp
        row = src[so:so + w * sbpp]
        if sbpp == 3:
            row = _rgb_to_rgba(row)
        do = ((dy + j) * dw + dx) * 4
        if opaque:
            dst[do:do + n] = row
            continue
        alpha = row[3::4]
        if alpha == full:
            dst[do:do + n] = row
            continue
        for m in _RUN.finditer(alpha):
            a, b = m.span()
            if alpha[a] == 0xFF:
                dst[do + 4 * a:do + 4 * b] = row[4 * a:4 * b]
                continue
            for i in range(a, b):
                p, q = do + 4 * i, 4 * i
                sa, da = row[q + 3], dst[p + 3]
                oa = sa * 255 + da * (255 - sa)          # 결과 알파 × 255
                k = da * (255 - sa)
                half = oa // 2
                dst[p] = (row[q] * sa * 255 + dst[p] * k + half) // oa
                dst[p + 1] = (row[q + 1] * sa * 255 + dst[p + 1] * k + half) // oa
                dst[p + 2] = (row[q + 2] * sa * 255 + dst[p + 2] * k + half) // oa
                dst[p + 3] = (oa + 127) // 255


@dataclass
class Placement:
    image_id: int
    pid: int             # p= (0 = 이름 없는 배치 — 누적된다)
    abs_row: int         # 스크롤 카운터 기준 절대 줄(⛔ 화면 줄이 아니다)
    col: int
    cols: int
    rows: int
    z: int = 0
    x_off: int = 0       # X= 셀 안 픽셀 오프셋
    y_off: int = 0
    src: tuple = (0, 0, 0, 0)   # x,y,w,h (0 = 전체)
    uid: int = 0         # 엔진 안에서 유일한 배치 번호(상대 배치의 부모 고리 — 모듈 docstring ★)
    parent: int = 0      # 상대 배치면 부모의 uid(0 = 보통 배치 — abs_row/col 이 진짜 자리)
    rel: tuple = (0, 0)  # 상대 배치의 (H, V) 칸 오프셋

    def screen_row(self, scrolled: int) -> int:
        return self.abs_row - scrolled


@dataclass
class Ctx:
    """명령이 도착한 순간의 화면 사정 — 패널이 채워 넘긴다."""
    alt: bool = False
    x: int = 0           # 커서 열(0 기준)
    y: int = 0           # 커서 화면 줄(0 기준)
    scrolled: int = 0    # 그 화면의 스크롤 카운터(단조 증가)
    lines: int = 24
    columns: int = 80


@dataclass
class Move:
    """배치 뒤 커서를 옮길 양(``C=0``일 때) — 패널이 적용한다(오른쪽 cols · 아래 rows-1 줄)."""
    cols: int
    rows: int


@dataclass
class Virtual:
    """유니코드 플레이스홀더용 가상 배치(``U=1``) — 화면 자리가 없다. ``src`` 는 쓸 그림 사각형
    (0 을 풀어 둔 픽셀 값), ``cols``×``rows`` 는 그림을 맞출 상자(칸)."""
    image_id: int
    pid: int
    cols: int
    rows: int
    z: int = 0
    src: tuple = (0, 0, 0, 0)
    uid: int = 0         # ``Placement.uid`` 와 한 계열(상대 배치의 부모가 될 수 있다)


class _Layer:
    __slots__ = ("images", "placements", "virtual")

    def __init__(self) -> None:
        self.images: "OrderedDict[int, Image]" = OrderedDict()   # LRU 순서(뒤 = 최근)
        self.placements: list = []                               # 삽입 순서
        # 가상 배치(``U=1``) — (그림 id, 배치 id) → Virtual. 차례 = 만든 차례(뒤 = 최근).
        self.virtual: "OrderedDict[tuple, Virtual]" = OrderedDict()


class _Pending:
    __slots__ = ("keys", "parts", "size", "error", "alt")

    def __init__(self, keys: dict, alt: bool) -> None:
        self.keys = keys
        self.parts: list = []
        self.size = 0
        self.error: Optional[GfxError] = None
        self.alt = alt


# ── 파싱 ────────────────────────────────────────────────────────────────────
def parse_command(body: str) -> tuple:
    """``k=v,k=v;payload`` → (dict, payload). 형식이 틀리면 GfxError(EINVAL)."""
    ctrl, _, payload = body.partition(";")
    keys: dict = {}
    if ctrl:
        for item in ctrl.split(","):
            if not item:
                continue
            k, eq, v = item.partition("=")
            if len(k) != 1 or not eq or not v:
                raise GfxError("EINVAL", "malformed control data")
            if k in _CHAR_KEYS and k != "f":
                if len(v) != 1:
                    raise GfxError("EINVAL", "malformed control data")
                keys[k] = v
                continue
            try:
                n = int(v, 10)
            except ValueError:
                raise GfxError("EINVAL", "malformed control data") from None
            if k in _SIGNED_KEYS:
                if not -(1 << 31) <= n < (1 << 31):
                    raise GfxError("EINVAL", "value out of range")
            elif not 0 <= n <= _MAX_U32:
                raise GfxError("EINVAL", "value out of range")
            keys[k] = n
    return keys, payload


def _b64(text: str) -> bytes:
    if len(text) % 4:
        text += "=" * (-len(text) % 4)     # kitty 는 패딩 생략을 받는다
    try:
        return binascii.a2b_base64(text.encode("ascii"), strict_mode=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        raise GfxError("EINVAL", "bad base64 data") from None


def _inflate(data: bytes, limit: int) -> bytes:
    """``o=z`` — **limit+1 바이트까지만** 푼다. 넘으면 EFBIG(압축 폭탄), 덜 끝났으면 EINVAL."""
    d = zlib.decompressobj()
    try:
        out = d.decompress(data, limit + 1)
    except zlib.error:
        raise GfxError("EINVAL", "bad zlib data") from None
    if len(out) > limit or d.unconsumed_tail:
        raise GfxError("EFBIG", "image too large")
    if not d.eof:
        raise GfxError("EINVAL", "truncated zlib data")
    return out


def png_size(data: bytes, *, animation: bool = False) -> tuple:
    try:
        return pngdecode.size(data, animation=animation)
    except pngdecode.PNGTooLarge as e:
        raise GfxError("EFBIG", str(e)) from None
    except pngdecode.PNGError as e:
        raise GfxError("EINVAL", str(e)) from None


def _png_rgba(data: bytes) -> bytes:
    try:
        return pngdecode.decode_rgba(data)
    except pngdecode.PNGTooLarge as e:
        raise GfxError("EFBIG", str(e)) from None
    except pngdecode.PNGError as e:
        raise GfxError("EINVAL", str(e)) from None


def _check_side(w: int, h: int) -> None:
    if w <= 0 or h <= 0:
        raise GfxError("EINVAL", "bad image size")
    if w > MAX_SIDE or h > MAX_SIDE:
        raise GfxError("EFBIG", "image too large")


def _expand_indexed(data: bytes, bpp: int) -> bytes:
    has_alpha = bpp == 4
    indices = data[::2] if has_alpha else data
    pixels = bytearray(len(indices) * bpp)
    for channel, table in enumerate(_INDEXED_TABLES):
        pixels[channel::bpp] = indices.translate(table)
    if has_alpha:
        pixels[3::4] = data[1::2]
    return bytes(pixels)


def decode_image(keys: dict, payload_b64: str, *, frame: bool = False) -> tuple:
    """전송 키 + base64 본문 → (fmt, w, h, 압축을 푼 바이트). 매체 검사는 부르는 쪽 몫이다."""
    fmt = keys.get("f", 32)
    if fmt not in _BPP and fmt != 100:
        raise GfxError("EINVAL", "unknown format")
    comp = keys.get("o")
    if comp not in (None, "z"):
        raise GfxError("EINVAL", "unknown compression")
    png_frame = frame and fmt == 100
    limit = pngdecode.MAX_BYTES if png_frame else MAX_IMAGE_BYTES
    encoded_limit = (limit + 2) // 3 * 4 if png_frame else MAX_ENCODED
    if len(payload_b64) > encoded_limit:
        raise GfxError("EFBIG", "image too large")
    raw = _b64(payload_b64)
    if fmt == 100:
        if comp == "z":
            raw = _inflate(raw, limit)
        if len(raw) > limit:
            raise GfxError("EFBIG", "image too large")
        w, h = png_size(raw, animation=png_frame)
        _check_side(w, h)
        return fmt, w, h, raw
    w, h = keys.get("s", 0), keys.get("v", 0)
    _check_side(w, h)
    expected = w * h * _BPP[fmt]
    if w * h * _BPP[_INDEXED_TO_RAW.get(fmt, fmt)] > MAX_IMAGE_BYTES:
        raise GfxError("EFBIG", "image too large")
    if comp == "z":
        raw = _inflate(raw, expected)
    if len(raw) < expected:
        raise GfxError("ENODATA", "insufficient image data")
    if len(raw) > expected:
        raise GfxError("EINVAL", "too much image data")
    return fmt, w, h, raw


_DELETE_MODES = "aincpxyzrf"    # ``a=d`` 가 아는 ``d=`` 값(소문자 · 대문자는 «데이터까지»)


def feature_keys(keys: dict) -> str:
    """기능 질의(``a=q,e=<동작>``)의 답에 붙일 키 — ``,e=T,C=1,U=1`` 꼴(모듈 docstring ★ 기능 질의).

    kitty ``supported_keys_for_query`` 의 동작별 목록·순서를 따르되 **우리가 그 값을 실제로 받는
    것**만 남긴다. 기본값(0·없음)은 안 싣는다. ``a``·``i``·``I``·``m``·``q`` 는 스펙대로 안 싣고,
    ``p`` 는 응답 머리(``_respond``)가 이미 싣는다. 모르는 동작이면 빈 글(= ``e`` 없음 = 미지원)."""
    act = keys.get("e")
    if not act or act not in "tTqpdfac":
        return ""
    out = [("e", act)]

    def add(k: str, ok=None) -> None:
        v = keys.get(k)
        if v and (ok is None or ok(v)):
            out.append((k, v))

    side = lambda v: v <= MAX_SIDE                                  # noqa: E731
    one = lambda v: v == 1                                          # noqa: E731
    if act in "tTqf":
        add("t", lambda v: v == "d")              # ⛔ 파일·공유메모리 매체는 EPERM 이다
        add("o", lambda v: v == "z")
        add("f", lambda v: v in ((24, 32, 100) if act == "f" else (8, 16, 24, 32, 100)))
        add("s", side)
        add("v", side)
        add("N", one)                             # 사용 힌트(transient) — 스펙: 무시해도 된다
        if act == "f":
            for k in "xycrzY":
                add(k)
            add("X", one)
    if act in "Tp":
        for k in "xywhXYcr":
            add(k)
        add("C", one)
        add("U", one)
        for k in "zPQHV":
            add(k)
    elif act == "d":
        add("d", lambda v: v.lower() in _DELETE_MODES)
        for k in "xyz":
            add(k)
    elif act == "a":
        add("s", lambda v: v <= 3)
        for k in "vrcz":
            add(k)
    elif act == "c":
        for k in "rcxywhXY":
            add(k)
        add("C", one)
    return "".join(",%s=%s" % kv for kv in out)


def _int_in(v, lo: int, hi: int) -> bool:
    return type(v) is int and lo <= v <= hi


def _restored_image(it) -> Optional[Image]:
    """재시작 상태 파일의 그림 한 장 → Image(틀리면 None). 평소 저장과 같은 상한으로 다시 잰다."""
    if not isinstance(it, dict):
        return None
    iid, number, fmt, w, h, data = (it.get(k) for k in ("id", "number", "fmt", "w", "h", "data"))
    if (not _int_in(iid, 1, _MAX_U32) or not _int_in(number, 0, _MAX_U32)
            or fmt not in (24, 32, 100) or type(fmt) is not int
            or not _int_in(w, 1, MAX_SIDE) or not _int_in(h, 1, MAX_SIDE)
            or not isinstance(data, str) or len(data) > MAX_ENCODED):
        return None
    try:
        raw = _b64(data)
        if fmt == 100:
            if png_size(raw) != (w, h):
                return None
        elif len(raw) != w * h * _BPP[fmt]:
            return None
    except GfxError:
        return None
    if len(raw) > MAX_IMAGE_BYTES:
        return None
    sixel = it.get("sixel") == 1 and fmt == 32
    indexed = it.get("indexed") == 1 and fmt in (24, 32) and not sixel
    return Image(iid, number, fmt, w, h, raw, sixel=sixel, indexed=indexed)


def _export_anim(a: Anim) -> dict:
    """재시작 상태 파일에 싣는 애니메이션(뿌리 밖의 프레임 · 간격 · 재생 상태). ``shown_at`` 은 시계가
    프로세스마다 달라 안 싣는다 — 복원이 그때 시각으로 다시 세운다."""
    return {"frames": [binascii.b2a_base64(f.data, newline=False).decode("ascii") for f in a.frames],
            "gaps": list(a.gaps), "current": a.current, "state": a.state,
            "max_loops": a.max_loops, "loop": a.loop}


def _restored_anim(d, img: Image, room: int) -> Optional[Anim]:
    """``_export_anim`` 값 → Anim(틀리면 None — 그때 그림은 뿌리 프레임만 산다). 평소 ``a=f`` 와 같은
    상한(``MAX_FRAMES`` · 프레임 = 뿌리 크기의 RGBA)을 다시 재고, 프레임 바이트 합이 ``room`` 을
    넘으면 **디코드하기 전에** 거절한다(변조된 상태 파일이 메모리를 못 부풀리게)."""
    if not isinstance(d, dict):
        return None
    frames, gaps = d.get("frames"), d.get("gaps")
    if (not isinstance(frames, list) or not frames or len(frames) + 1 > MAX_FRAMES
            or not isinstance(gaps, list) or len(gaps) != len(frames) + 1
            or not all(_int_in(g, 0, _MAX_U32) for g in gaps)):
        return None
    cur, state, max_loops, loop = (d.get(k) for k in ("current", "state", "max_loops", "loop"))
    if (not _int_in(cur, 1, len(gaps)) or not _int_in(state, 0, 3)
            or not _int_in(max_loops, 0, _MAX_U32) or not _int_in(loop, 0, _MAX_U32)):
        return None
    size = img.width * img.height * 4
    if size * len(frames) > room:
        return None
    out = []
    for f in frames:
        if not isinstance(f, str) or len(f) > MAX_ENCODED:
            return None
        try:
            raw = _b64(f)
        except GfxError:
            return None
        if len(raw) != size:
            return None
        out.append(Image(img.id, img.number, 32, img.width, img.height, raw))
    return Anim(frames=out, gaps=list(gaps), current=cur, state=state, max_loops=max_loops,
                loop=loop)


def _restored_placement(it, base: int) -> Optional[Placement]:
    if not isinstance(it, dict):
        return None
    src = it.get("src")
    vals = [it.get(k) for k in ("image_id", "pid", "srow", "col", "cols", "rows", "z", "x", "y")]
    if not all(type(v) is int for v in vals):
        return None
    iid, pid, srow, col, cols, rows, z, x, y = vals
    if (not _int_in(cols, 1, MAX_CELLS) or not _int_in(rows, 1, MAX_CELLS)
            or not _int_in(pid, 0, _MAX_U32) or not _int_in(col, 0, 1 << 16)
            or not _int_in(srow, -(1 << 31), 1 << 16)
            or not _int_in(x, 0, _MAX_U32) or not _int_in(y, 0, _MAX_U32)
            or not -(1 << 31) <= z < (1 << 31)
            or not (isinstance(src, list) and len(src) == 4
                    and all(_int_in(v, 0, _MAX_U32) for v in src))):
        return None
    rel = _restored_rel(it)
    if rel is None:
        return None
    uid, parent, h, v = rel
    return Placement(image_id=iid, pid=pid, abs_row=base + srow, col=col, cols=cols,
                     rows=rows, z=z, x_off=x, y_off=y, src=tuple(src),
                     uid=uid, parent=parent, rel=(h, v))


_MAX_UID = (1 << 62) - 1


def _restored_rel(it: dict) -> Optional[tuple]:
    """배치 번호·상대 배치 칸(재시작 상태 파일) → (uid, parent, H, V). 옛 파일(칸 없음)은 0 들이다
    (uid 0 = 복원이 새로 붙인다). 틀리면 None."""
    uid, parent = it.get("uid", 0), it.get("parent", 0)
    h, v = it.get("h", 0), it.get("v", 0)
    if (not _int_in(uid, 0, _MAX_UID) or not _int_in(parent, 0, _MAX_UID)
            or not _int_in(h, -(1 << 31), (1 << 31) - 1)
            or not _int_in(v, -(1 << 31), (1 << 31) - 1)
            or (parent and parent == uid)):
        return None
    return uid, parent, h, v


def _clip_left(e: dict) -> Optional[dict]:
    """와이어 항목의 열이 GUI 가 받는 범위(``0..=u16``) 밖이면 고친다 — 상대 배치의 음수 ``H`` 로
    왼쪽 밖에 선 그림은 밖으로 나간 칸만큼 원본을 잘라 0열에 세우고(셀 안 ``X`` 오프셋은 버린다 —
    근사), 다 나갔거나 오른쪽으로 너무 멀면 None(안 싣는다)."""
    col, cols = e["col"], e["cols"]
    if col > _MAX_WIRE_COL:
        return None
    if col >= 0:
        return e
    k = -col
    if k >= cols:
        return None
    sx, sy, sw, sh = e["src"]
    dx = sw * k // cols
    e.update(col=0, cols=cols - k, x=0, src=[sx + dx, sy, sw - dx, sh])
    return e


def _restored_virtual(it) -> Optional[Virtual]:
    if not isinstance(it, dict):
        return None
    src = it.get("src")
    vals = [it.get(k) for k in ("image_id", "pid", "cols", "rows", "z")]
    if not all(type(v) is int for v in vals):
        return None
    iid, pid, cols, rows, z = vals
    if (not _int_in(iid, 1, _MAX_U32) or not _int_in(pid, 0, _MAX_U32)
            or not _int_in(cols, 1, MAX_CELLS) or not _int_in(rows, 1, MAX_CELLS)
            or not -(1 << 31) <= z < (1 << 31)
            or not (isinstance(src, list) and len(src) == 4
                    and all(_int_in(v, 0, MAX_SIDE) for v in src))
            or src[2] < 1 or src[3] < 1):
        return None
    uid = it.get("uid", 0)
    if not _int_in(uid, 0, _MAX_UID):
        return None
    return Virtual(iid, pid, cols, rows, z, tuple(src), uid)


# ── 엔진 ────────────────────────────────────────────────────────────────────
class ImageEngine:
    """패널 하나의 kitty 그래픽 상태(main/alt 두 층 + 청크 조립 중인 전송 하나).

    ``reply(str)`` — 앱에게 돌려줄 응답(패널 pty 입력). ``display_ok()`` — 지금 그림을 그릴 클라가
    있는가(S1 에선 늘 거짓). ``budget`` — 서버 전체 공유 예산(시험은 자기 것을 준다).
    ``cell_px()`` — 지금 셀 하나의 (폭, 높이) 픽셀(없으면 ``DEFAULT_CELL_PX``)."""

    def __init__(self, reply: Optional[Callable[[str], None]] = None,
                 display_ok: Optional[Callable[[], bool]] = None,
                 budget: Optional[ByteBudget] = None,
                 pane_limit: int = MAX_PANE_BYTES,
                 cell_px: Optional[Callable[[], tuple]] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.reply = reply
        # 자동 재생의 시계(``Anim.shown_at``) — 서버 ``AnimTimer`` 와 같은 것이어야 한다(시험은 가짜를 준다).
        self.clock = clock
        # 애니메이션을 한 번이라도 받았나 — 패널이 APC 마다 서버 시계를 깨울지 싸게 가른다(``Pane._on_apc``).
        self.has_anim = False
        self.display_ok = display_ok or (lambda: False)
        self.cell_px = cell_px or (lambda: DEFAULT_CELL_PX)
        self.budget = budget if budget is not None else GLOBAL_BUDGET
        self.pane_limit = pane_limit
        self.main = _Layer()
        self.alt = _Layer()
        self.pending: Optional[_Pending] = None
        self.used = 0
        self._next_auto = 1 << 24     # 이름 없는 그림·I= 그림에 우리가 붙이는 id
        self._next_uid = 1            # 배치 번호(``Placement.uid`` · 상대 배치의 부모 고리)
        self.budget.register(self)

    def _new_uid(self) -> int:
        uid = self._next_uid
        self._next_uid += 1
        return uid

    # ── 상대 배치(P/Q/H/V · 모듈 docstring ★) ──
    @staticmethod
    def _index(layer: _Layer) -> dict:
        """uid → 배치(보통·가상) — 부모 고리를 푸는 색인."""
        idx = {p.uid: p for p in layer.placements}
        for v in layer.virtual.values():
            idx[v.uid] = v
        return idx

    @staticmethod
    def _chain(idx: dict, p: Placement) -> Optional[tuple]:
        """상대 배치의 사슬을 뿌리까지 푼다 → (뿌리, 줄 오프셋 합, 열 오프셋 합). 뿌리는 보통 배치나
        가상 배치다. 고리가 끊겼거나(부모가 사라짐) ``MAX_REL_DEPTH`` 단을 넘으면 None."""
        dv = dh = 0
        node = p
        for _ in range(MAX_REL_DEPTH + 1):
            if not (isinstance(node, Placement) and node.parent):
                return node, dv, dh
            dh += node.rel[0]
            dv += node.rel[1]
            node = idx.get(node.parent)
            if node is None:
                return None
        return None

    def _anchor(self, idx: Optional[dict], p: Placement) -> Optional[tuple]:
        """배치의 지금 자리 → (abs_row, col). 상대 배치는 부모 자리 + 오프셋이고, 뿌리가 가상
        배치이거나 사슬이 끊겼으면 None(화면 자리가 없다)."""
        if not p.parent:
            return p.abs_row, p.col
        got = self._chain(idx or {}, p)
        if got is None or not isinstance(got[0], Placement):
            return None
        root, dv, dh = got
        return root.abs_row + dv, root.col + dh

    @staticmethod
    def _has_relative(layer: _Layer) -> bool:
        return any(p.parent for p in layer.placements)

    def _sweep(self, layer: _Layer) -> None:
        """부모가 사라진(또는 사슬이 단 수 상한을 넘는) 상대 배치를 지운다. 그래서 배치가 하나도 안
        남은 그 그림도 놓는다(스펙 «If the image … has no more placements, the image is deleted as
        well» · kitty ``grman_update_layers``). 끊긴 고리 뒤의 자손은 같은 끊김을 지나므로 한 번에
        다 걸린다."""
        if not self._has_relative(layer):
            return
        idx = self._index(layer)
        dead = [p for p in layer.placements if p.parent and self._chain(idx, p) is None]
        if not dead:
            return
        gone = {id(p) for p in dead}
        layer.placements = [p for p in layer.placements if id(p) not in gone]
        live = {p.image_id for p in layer.placements} | {k[0] for k in layer.virtual}
        for iid in {p.image_id for p in dead} - live:
            self._free(layer, iid)

    def _after_drop(self, layer: _Layer) -> None:
        """배치를 버린 뒤 — 고아가 된 상대 배치와 배치 없는 sixel 그림을 치운다."""
        self._sweep(layer)
        self._gc_sixel(layer)

    def _parent_uid(self, layer: _Layer, keys: dict, uid: int) -> int:
        """``P``/``Q`` → 부모 배치의 uid. ``uid`` = 다시 놓기라 이어받을 번호(새 배치면 0) — 고리
        검사에 쓴다. 틀리면 GfxError(kitty 의 errno 이름)."""
        pimg = layer.images.get(keys["P"])
        if pimg is None or pimg.sixel:
            raise GfxError("ENOPARENT", "parent image not found")
        q = keys.get("Q", 0)
        cands = [p for p in layer.placements if p.image_id == pimg.id]
        cands += [v for v in layer.virtual.values() if v.image_id == pimg.id]
        if q:
            cands = [c for c in cands if c.pid == q]
        if not cands:
            raise GfxError("ENOPARENT", "parent placement not found")
        par = min(cands, key=lambda c: c.uid)        # Q 없음 = 가장 오래된 배치(kitty)
        if uid and par.uid == uid:
            raise GfxError("EINVAL", "placement refers to itself as its own parent")
        idx = self._index(layer)
        node, depth = par, 0
        while True:
            if uid and node.uid == uid:
                raise GfxError("ECYCLE", "parent reference creates a cycle")
            depth += 1
            if depth > MAX_REL_DEPTH:
                raise GfxError("ETOODEEP", "too many levels of parent references")
            if not (isinstance(node, Placement) and node.parent):
                return par.uid
            node = idx.get(node.parent)
            if node is None:
                raise GfxError("ENOPARENT", "parent placement not found")

    # ── 공개: 상태 보기 ──
    def layer(self, alt: bool) -> _Layer:
        return self.alt if alt else self.main

    def images(self, alt: bool = False) -> dict:
        return dict(self.layer(alt).images)

    def placements(self, alt: bool = False) -> list:
        return list(self.layer(alt).placements)

    def visible(self, ctx: Ctx) -> list:
        """화면에 걸치는 배치 → [(Placement, 화면 줄)]."""
        layer = self.layer(ctx.alt)
        idx = self._index(layer) if self._has_relative(layer) else None
        out = []
        for p in layer.placements:
            at = self._anchor(idx, p)
            if at is None:
                continue
            row = at[0] - ctx.scrolled
            if row + p.rows > 0 and row < ctx.lines:
                out.append((p, row))
        return out

    # ── 공개: 와이어(S2) ──
    def wire_placements(self, alt: bool, scrolled: int, history_len: int,
                        top: int, lines: int) -> list:
        """S2 ``img-place`` 의 ``placements`` — 보이는 창 **+ 위아래 한 화면 여유**에 걸치는 배치.

        ``row`` 는 «스크롤백+화면» 절대 인덱스다 — ``screen``/``screen-delta`` 의 ``top`` 과
        **같은 좌표계**(``Pane.viewport_window`` 의 start)라 클라가 ``row - top`` 으로 화면 줄을
        얻는다. 스크롤 카운터 앵커(``abs_row``)를 그 계열로 옮기는 식은
        ``abs_row - scrolled + len(history)`` 이다(스크롤백이 deque maxlen 으로 잘리면 카운터는
        늘고 길이는 그대로라 그 차가 줄어 — 그림이 글과 함께 올라간다)."""
        layer = self.layer(alt)
        base = history_len - scrolled
        lo, hi = top - lines, top + 2 * lines
        idx = self._index(layer) if self._has_relative(layer) else None
        out = []
        for p in layer.placements:
            img = layer.images.get(p.image_id)
            if img is None:
                continue
            at = self._anchor(idx, p)            # 상대 배치 = 부모 자리 + 오프셋(가상 뿌리는 None)
            if at is None:
                continue
            row = at[0] + base
            if row + p.rows <= lo or row >= hi:
                continue
            e = _clip_left({"hash": img.shown.hash, "row": row, "col": at[1], "cols": p.cols,
                            "rows": p.rows, "z": p.z, "x": p.x_off, "y": p.y_off,
                            "src": list(p.src)})
            if e is not None:
                out.append(e)
        return out

    def image_by_hash(self, h: str) -> Optional[Image]:
        """``img-get`` 이 찾는 그림(두 층 모두 · 애니메이션 프레임 포함). 없으면 None."""
        for layer in (self.main, self.alt):
            for img in layer.images.values():
                if img.hash == h:
                    return img
                if img.anim is not None:
                    for f in img.anim.frames:
                        if f.hash == h:
                            return f
        return None

    @property
    def empty(self) -> bool:
        return (self.used == 0 and not self.main.placements and not self.alt.placements
                and not self.main.virtual and not self.alt.virtual and self.pending is None)

    # ── 공개: 유니코드 플레이스홀더(후속) ──
    def has_virtual(self, alt: bool) -> bool:
        return bool(self.layer(alt).virtual)

    def wire_placeholders(self, alt: bool, rows, columns: int) -> list:
        """플레이스홀더 셀 → ``img-place`` 항목(``wire_placements`` 와 같은 모양 · 한 줄짜리).

        ``rows`` = ``(절대 행, 행)`` 들 — 절대 행은 ``wire_placements`` 의 ``row`` 와 같은 좌표계
        (스크롤백+화면 인덱스)다. 가상 배치가 없으면 행을 읽지도 않는다."""
        layer = self.layer(alt)
        if not layer.virtual:
            return []
        from . import kittyplaceholder as kp
        cell_px = self.cell_px()
        out: list = []

        def resolve(fg, ul, msb):
            vp = self._resolve_placeholder(layer, fg, ul, msb)
            if vp is None:
                return None
            return ((vp.image_id, vp.pid), vp.src, (vp.cols, vp.rows), cell_px)

        corner: dict = {}             # 가상 배치 uid → (최소 행, 최소 열) — 상대 배치의 부모 자리

        def emit(absrow, x, n, key, src, at):
            vp = layer.virtual.get(key)
            img = layer.images.get(key[0])
            if vp is None or img is None:
                return
            # ``box`` = [상자 열 수, 줄 수, 이 띠의 상자 안 줄, 첫 열](pytmux-892) — 정본 TUI 가 호스트
            # kitty 에 **가상 배치 하나**(그 상자 그대로)를 세우고 띠는 칸 부호로만 고르게 한다(호스트는
            # 가상 배치의 자르기를 무시한다 · 실측). 모르는 칸이라 GUI(serde 기본)·옛 클라는 무시한다.
            out.append({"hash": img.shown.hash, "row": absrow, "col": x, "cols": n, "rows": 1,
                        "z": vp.z, "x": 0, "y": 0, "src": list(src),
                        "box": [vp.cols, vp.rows, at[0], at[1]]})
            r0, c0 = corner.get(vp.uid, (absrow, x))
            corner[vp.uid] = (min(r0, absrow), min(c0, x))

        kp.wire_rows(rows, columns, resolve, emit)
        if corner and self._has_relative(layer):
            # 뿌리가 가상 배치인 상대 배치 — 부모 자리 = 그 플레이스홀더 칸들의 최소 행·최소 열(스펙).
            idx = self._index(layer)
            for p in layer.placements:
                if not p.parent:
                    continue
                got = self._chain(idx, p)
                img = layer.images.get(p.image_id)
                if got is None or img is None or not isinstance(got[0], Virtual):
                    continue
                root, dv, dh = got
                at = corner.get(root.uid)
                if at is None:
                    continue
                e = _clip_left({"hash": img.shown.hash, "row": at[0] + dv, "col": at[1] + dh,
                                "cols": p.cols, "rows": p.rows, "z": p.z, "x": p.x_off,
                                "y": p.y_off, "src": list(p.src)})
                if e is not None:
                    out.append(e)
        return out

    def _resolve_placeholder(self, layer: _Layer, fg, ul, msb) -> Optional[Virtual]:
        """플레이스홀더 칸의 색(전경 = 그림 id 아래 24비트 · 밑줄 = 배치 id)과 최상위 바이트 →
        그 칸이 가리키는 **살아 있는** 가상 배치(그림도 있어야 한다). 없으면 None.
        와이어(``wire_placeholders``)와 글리프 숨김(``placeholder_blanks``)이 같은 판정을 쓴다."""
        from . import kittyplaceholder as kp
        pids = kp.color_ids(ul) or (0,)
        for low in kp.color_ids(fg):
            iid = (msb << 24) | low
            if not iid or iid not in layer.images:
                continue
            vp = self._virtual_for(layer, iid, pids)
            if vp is not None:
                return vp
        return None

    def placeholder_sig(self, alt: bool) -> tuple:
        """글리프 숨김 판정이 기대는 상태의 지문 — 그림이 있는 가상 배치의 키들. 행 캐시
        (``Pane.render`` 빠른 길)가 이 값이 바뀌면 행을 다시 만든다(셀은 그대로인데 ``a=d`` 로
        배치가 사라지면 글리프가 다시 보여야 한다)."""
        layer = self.layer(alt)
        if not layer.virtual:
            return ()
        return tuple(k for k in layer.virtual if k[0] in layer.images)

    def placeholder_blanks(self, alt: bool, line, columns: int) -> Optional[set]:
        """한 행에서 살아 있는 가상 배치로 풀리는 플레이스홀더 칸의 열 집합(없으면 None).

        그 칸은 그림이 서는 자리라 클라에 글리프(``U+10EEEE`` — 사설 영역)를 보내지 않는다
        (``Pane._serialize_row`` 가 빈칸으로 바꾼다). 그림이 투명하거나 ``z<0`` 이면 그 아래 글리프가
        비치기 때문이다 — kitty 도 풀린 플레이스홀더의 글리프는 안 그린다. 판정은 와이어와 같은
        ``_resolve_placeholder`` 이고 상자 여백 칸(그림이 안 닿는 칸)도 포함한다(kitty 도 그 칸에
        글리프를 그리지 않는다). 풀리지 않는 칸(그림·배치 없음)은 그대로 둔다."""
        layer = self.layer(alt)
        if not layer.virtual:
            return None
        from . import kittyplaceholder as kp
        cells = kp.scan_line(line, columns)
        if not cells:
            return None
        out: set = set()
        cache: dict = {}
        for x, fg, ul, _row, _col, msb in cells:
            k = (fg, ul, msb)
            if k not in cache:
                cache[k] = self._resolve_placeholder(layer, fg, ul, msb) is not None
            if cache[k]:
                out.add(x)
        return out or None

    @staticmethod
    def _virtual_for(layer: _Layer, iid: int, pids: tuple) -> Optional[Virtual]:
        """그림 ``iid`` 의 가상 배치 — 배치 id 후보 중 있는 것, ``0`` 이면 가장 최근 것."""
        for pid in pids:
            if pid:
                vp = layer.virtual.get((iid, pid))
                if vp is not None:
                    return vp
            else:
                for (i, _p), vp in reversed(layer.virtual.items()):
                    if i == iid:
                        return vp
        return None

    # ── 공개: 파서가 부른다 ──
    def handle(self, body: str, ctx: Ctx, cut: bool = False) -> Optional[Move]:
        """APC ``G`` 본문 하나를 처리한다. 커서를 옮겨야 하면 Move 를 돌려준다.

        ``cut`` = 파서가 본문을 상한(MAX_APC_BODY)에서 잘랐다 — 반쪽 base64 는 쓰레기이므로
        그 전송을 실패로 접는다(OSC 52 의 «잘렸으면 안 쓴다» 와 같은 규칙)."""
        try:
            keys, payload = parse_command(body)
        except GfxError as e:
            if self.pending is not None:      # 청크 조립 중 깨진 조각 → 전송 전체 실패
                pend, self.pending = self.pending, None
                self._respond(pend.keys, e)
            return None
        if keys.get("a") == "q" and "e" in keys:
            # 기능 질의 — 본문도 진행 중인 청크 조립도 안 건드린다(스펙 · 모듈 docstring ★ 기능 질의).
            self._feature_query(keys)
            return None
        if self.pending is not None:
            return self._continue(keys, payload, ctx, cut)
        if cut:
            self._respond(keys, GfxError("EFBIG", "escape code too long"))
            return None
        action = keys.get("a", "t")
        try:
            if action in ("t", "T", "q", "f"):
                return self._transmit(keys, payload, ctx, action)
            if action == "p":
                return self._put(keys, ctx)
            if action == "d":
                self._delete(keys, ctx)
                return None
            if action == "a":
                self._control(keys, ctx)
                return None
            if action == "c":
                self._compose(keys, ctx)
                return None
            raise GfxError("EINVAL", "unsupported action")
        except GfxError as e:
            self._respond(keys, e)
            return None

    def _feature_query(self, keys: dict) -> None:
        """``a=q,e=<동작>`` → ``i=…,e=…,<받는 키>;OK``(``feature_keys``). ``i`` 가 없으면 답하지 않는다
        (kitty) · 그릴 클라가 없으면 ``ENOTSUP``(``e`` 없음 = 미지원)."""
        if not keys.get("i"):
            return
        if not self.display_ok():
            self._respond(keys, GfxError("ENOTSUP", "no graphics capable client"))
            return
        self._respond(keys, None, extra=feature_keys(keys))

    # ── 전송 ──
    def _transmit(self, keys: dict, payload: str, ctx: Ctx, action: str) -> Optional[Move]:
        # ⛔ 매체 가드 — 본문이 **서버 쪽 경로**인 매체는 열지 않는다(모듈 docstring).
        medium = keys.get("t", "d")
        if medium != "d":
            raise GfxError("EPERM", "transmission medium not allowed")
        if keys.get("i") and keys.get("I"):
            raise GfxError("EINVAL", "both i and I given")
        if keys.get("m", 0) == 1:
            pend = _Pending(keys, ctx.alt)
            self.pending = pend
            self._append(pend, payload)
            return None
        return self._finish(keys, payload, ctx, action)

    def _append(self, pend: _Pending, part: str) -> None:
        if pend.error is not None:
            return
        pend.size += len(part)
        limit = MAX_ENCODED
        if pend.keys.get("a") == "f" and pend.keys.get("f") == 100:
            limit = (pngdecode.MAX_BYTES + 2) // 3 * 4
        if pend.size > limit:
            pend.error = GfxError("EFBIG", "image too large")
            pend.parts = []                   # 이미 모은 것도 즉시 놓는다
            return
        pend.parts.append(part)

    def _continue(self, keys: dict, payload: str, ctx: Ctx, cut: bool) -> Optional[Move]:
        """청크 이어받기 — 뒤 청크의 키는 ``m``(과 ``q``)만 본다(스펙). 배치는 **마지막 조각이
        도착한 순간**의 커서에 놓인다(``ctx`` — kitty 와 같다)."""
        pend = self.pending
        assert pend is not None
        if cut and pend.error is None:
            pend.error = GfxError("EFBIG", "escape code too long")
            pend.parts = []
        self._append(pend, payload)
        if "q" in keys:
            pend.keys["q"] = keys["q"]
        if keys.get("m", 0) == 1:
            return None
        self.pending = None
        if pend.error is not None:
            self._respond(pend.keys, pend.error)
            return None
        action = pend.keys.get("a", "t")
        try:
            return self._finish(pend.keys, "".join(pend.parts), ctx, action)
        except GfxError as e:
            self._respond(pend.keys, e)
            return None

    def _finish(self, keys: dict, payload: str, ctx: Ctx, action: str) -> Optional[Move]:
        fmt, w, h, data = decode_image(keys, payload, frame=action == "f")
        if action == "q":
            # 질의: 검증만 하고 저장하지 않는다. 그릴 클라가 없으면 정직하게 «미지원».
            if not self.display_ok():
                raise GfxError("ENOTSUP", "no graphics capable client")
            self._respond(keys, None)
            return None
        if action == "f":
            self._frame(keys, fmt, w, h, data, ctx)
            return None
        img = self._store(keys, fmt, w, h, data, ctx.alt)
        if action == "T":
            return self._place(img, keys, ctx)
        self._respond(keys, None, img)
        return None

    def _store(self, keys: dict, fmt: int, w: int, h: int, data: bytes, alt: bool) -> Image:
        raw_fmt = _INDEXED_TO_RAW.get(fmt, fmt)
        indexed = raw_fmt != fmt
        n = w * h * _BPP[raw_fmt] if indexed else len(data)
        if n > self.pane_limit:
            raise GfxError("EFBIG", "image too large")
        layer = self.layer(alt)
        iid = keys.get("i", 0)
        number = keys.get("I", 0)
        if iid and iid in layer.images:
            self._free(layer, iid)            # 같은 id 재전송 = 옛 그림·배치를 갈아 끼운다
        if not iid:
            iid = self._alloc_id(layer)
        # 패널 예산: LRU 로 비운다(방금 넣을 것은 아직 없다).
        while self.used + n > self.pane_limit or self._count() >= MAX_IMAGES:
            if not self._evict_one():
                raise GfxError("EFBIG", "image too large")
        for lyr in (self.main, self.alt):
            self._sweep(lyr)                  # 갈아 끼우기·축출이 부모를 지웠으면 자식도(상대 배치)
        if not self.budget.allows(n):
            raise GfxError("ENOSPC", "graphics memory exhausted")
        if indexed:
            data = _expand_indexed(data, _BPP[raw_fmt])
        img = Image(iid, number, raw_fmt, w, h, data, indexed=indexed)
        layer.images[iid] = img
        self.used += n
        return img

    def _alloc_id(self, layer: _Layer) -> int:
        while True:
            iid = self._next_auto
            self._next_auto = iid + 1 if iid < _MAX_U32 else 1 << 24
            if iid not in self.main.images and iid not in self.alt.images:
                return iid

    def _count(self) -> int:
        return len(self.main.images) + len(self.alt.images)

    def _evict_one(self) -> bool:
        """가장 오래 안 쓴 그림 하나(배치 포함)를 버린다. alt 쪽(곧 버려질 층)부터."""
        for layer in (self.alt, self.main):
            if layer.images:
                iid = next(iter(layer.images))
                self._free(layer, iid)
                return True
        return False

    def _free(self, layer: _Layer, iid: int) -> None:
        img = layer.images.pop(iid, None)
        if img is not None:
            self.used -= img.held              # 애니메이션 프레임까지(``Image.held``)
        layer.placements = [p for p in layer.placements if p.image_id != iid]
        for k in [k for k in layer.virtual if k[0] == iid]:
            del layer.virtual[k]

    # ── 배치 ──
    def _find(self, layer: _Layer, keys: dict) -> Optional[Image]:
        iid, number = keys.get("i", 0), keys.get("I", 0)
        if iid:
            return layer.images.get(iid)
        if number:
            # 같은 번호가 여럿이면 가장 최근 것(스펙).
            for img in reversed(layer.images.values()):
                if img.number == number:
                    return img
        return None

    def _put(self, keys: dict, ctx: Ctx) -> Optional[Move]:
        img = self._find(self.layer(ctx.alt), keys)
        if img is None:
            raise GfxError("ENOENT", "image not found")
        return self._place(img, keys, ctx)

    def _place(self, img: Image, keys: dict, ctx: Ctx) -> Optional[Move]:
        if keys.get("U", 0):
            if keys.get("P", 0):
                raise GfxError("EINVAL", "virtual placement cannot be relative")
            return self._place_virtual(img, keys, ctx)
        layer = self.layer(ctx.alt)
        layer.images.move_to_end(img.id)      # LRU: 놓인 그림은 최근에 쓴 것
        sx, sy = keys.get("x", 0), keys.get("y", 0)
        sw = keys.get("w", 0) or max(0, img.width - sx)
        sh = keys.get("h", 0) or max(0, img.height - sy)
        cw, ch = self.cell_px()          # 클라가 알린 셀 크기(S2 나머지) — 없으면 10×20
        cols = keys.get("c", 0) or max(1, -(-(sw + keys.get("X", 0)) // cw))
        rows = keys.get("r", 0) or max(1, -(-(sh + keys.get("Y", 0)) // ch))
        if cols > MAX_CELLS or rows > MAX_CELLS:
            raise GfxError("EINVAL", "placement too large")
        pid = keys.get("p", 0)
        # 다시 놓기(같은 i·p)는 같은 배치다 — uid 를 이어받아 그 자식(상대 배치)이 따라온다.
        old = (next((p for p in layer.placements if p.image_id == img.id and p.pid == pid), None)
               if pid else None)
        uid = old.uid if old is not None else 0
        parent = self._parent_uid(layer, keys, uid) if keys.get("P", 0) else 0
        if pid:
            layer.placements = [p for p in layer.placements
                                if not (p.image_id == img.id and p.pid == pid)]
        layer.placements.append(Placement(
            image_id=img.id, pid=pid,
            abs_row=ctx.scrolled + ctx.y,     # ★ 스크롤 카운터 앵커(모듈 docstring) — 상대 배치는 안 쓴다
            col=ctx.x, cols=cols, rows=rows, z=keys.get("z", 0),
            x_off=keys.get("X", 0), y_off=keys.get("Y", 0), src=(sx, sy, sw, sh),
            uid=uid or self._new_uid(), parent=parent,
            rel=(keys.get("H", 0), keys.get("V", 0)) if parent else (0, 0)))
        if len(layer.placements) > MAX_PLACEMENTS:
            del layer.placements[0]
        self._sweep(layer)                    # 축출·다시 놓기로 끊기거나 깊어진 사슬
        if self.display_ok():
            self._respond(keys, None, img)
        else:
            self._respond(keys, GfxError("ENOTSUP", "no graphics capable client"), img)
        if parent or keys.get("C", 0) == 1:
            return None                       # 상대 배치는 C 와 무관하게 커서를 안 옮긴다(스펙)
        return Move(cols, rows)

    def _place_virtual(self, img: Image, keys: dict, ctx: Ctx) -> None:
        """``U=1`` — 가상 배치만 만든다(화면 자리 없음 · 커서 안 옮김 · 모듈 docstring ★).
        같은 (그림, 배치 id)는 갈아 끼운다. 응답 규칙은 보통 배치와 같다(그릴 클라가 없으면
        ENOTSUP — 앱이 플레이스홀더를 찍어 봐야 아무도 안 그린다)."""
        from .kittyplaceholder import box_size
        layer = self.layer(ctx.alt)
        layer.images.move_to_end(img.id)
        sx, sy = keys.get("x", 0), keys.get("y", 0)
        sw = keys.get("w", 0) or max(0, img.width - sx)
        sh = keys.get("h", 0) or max(0, img.height - sy)
        if sw <= 0 or sh <= 0 or sx + sw > img.width or sy + sh > img.height:
            raise GfxError("EINVAL", "bad source rectangle")
        cols, rows = box_size(keys.get("c", 0), keys.get("r", 0), sw, sh, self.cell_px())
        if cols > MAX_CELLS or rows > MAX_CELLS:
            raise GfxError("EINVAL", "placement too large")
        key = (img.id, keys.get("p", 0))
        old = layer.virtual.pop(key, None)
        # 다시 놓기는 같은 배치다 — uid 를 이어받아 이 가상 배치를 부모로 둔 상대 배치가 따라온다.
        layer.virtual[key] = Virtual(img.id, key[1], cols, rows, keys.get("z", 0),
                                     (sx, sy, sw, sh), old.uid if old else self._new_uid())
        while len(layer.virtual) > MAX_PLACEMENTS:
            del layer.virtual[next(iter(layer.virtual))]
        self._sweep(layer)
        if self.display_ok():
            self._respond(keys, None, img)
        else:
            self._respond(keys, GfxError("ENOTSUP", "no graphics capable client"), img)
        return None

    # ── 애니메이션(a=f / a=a / a=c · 모듈 docstring ★ 애니메이션) ──
    def _anim_target(self, layer: _Layer, keys: dict) -> Image:
        """애니메이션 명령이 가리키는 그림(``i``/``I``). 없으면 ENOENT(kitty «Animation command refers
        to non-existent image»). sixel 그림은 앱이 부를 id 가 없으므로 없는 것으로 본다."""
        img = self._find(layer, keys) if (keys.get("i") or keys.get("I")) else None
        if img is None or img.sixel:
            raise GfxError("ENOENT", "animation command refers to non-existent image")
        return img

    def _anim(self, img: Image) -> Anim:
        if img.anim is None:
            img.anim = Anim()
            self.has_anim = True
        return img.anim

    @staticmethod
    def _pixels(img: Image, k: int) -> bytes:
        """k 번 프레임의 RGBA. PNG 뿌리의 픽셀은 여기서 푼다."""
        if k >= 2:
            return img.anim.frames[k - 2].data
        if img.fmt == 100:
            return _png_rgba(img.data)
        return img.data if img.fmt == 32 else _rgb_to_rgba(img.data)

    def _make_room(self, n: int, layer: _Layer, keep: int) -> None:
        """``n`` 바이트가 더 든다 — 패널 예산은 **다른** 그림을 LRU 로 비워 만들고, 그래도 안 되거나
        서버 전체 예산이 모자라면 ENOSPC(``_store`` 와 같은 규칙 · 애니메이션 중인 그림은 안 비운다)."""
        if n <= 0:
            return
        while self.used + n > self.pane_limit:
            victim = next(((lyr, iid) for lyr in (self.alt, self.main) for iid in lyr.images
                           if not (lyr is layer and iid == keep)), None)
            if victim is None:
                raise GfxError("ENOSPC", "graphics memory exhausted")
            self._free(*victim)
            for lyr in (self.main, self.alt):
                self._sweep(lyr)
        if not self.budget.allows(n):
            raise GfxError("ENOSPC", "graphics memory exhausted")

    def _set_frame(self, layer: _Layer, img: Image, k: int, rgba: bytes) -> None:
        """k 번 프레임을 ``rgba`` 로 갈아 끼운다(새 ``Image`` — 해시는 내용마다 새로 센다). 뿌리를
        고치면 뿌리가 RGBA 가 된다(RGB 뿌리면 바이트가 는다 — 예산을 다시 잰다)."""
        if k >= 2:
            img.anim.frames[k - 2] = Image(img.id, img.number, 32, img.width, img.height, rgba)
            return
        self._make_room(len(rgba) - img.nbytes, layer, img.id)
        self.used += len(rgba) - img.nbytes
        layer.images[img.id] = Image(img.id, img.number, 32, img.width, img.height, rgba,
                                     anim=img.anim)

    def _frame(self, keys: dict, fmt: int, w: int, h: int, data: bytes, ctx: Ctx) -> None:
        """``a=f`` — 프레임 하나를 만들거나(``r`` 없음) 고친다(``r`` = 있는 프레임)."""
        layer = self.layer(ctx.alt)
        img = self._anim_target(layer, keys)
        if img.indexed or fmt in _INDEXED_TO_RAW:
            raise GfxError("EINVAL", "animation is not supported for indexed color images")
        W, H = img.width, img.height
        if w > W or h > H:
            raise GfxError("EINVAL", "frame data larger than image")
        if fmt == 100:
            data, fmt = _png_rgba(data), 32
        count = img.anim.count if img.anim is not None else 1
        r = keys.get("r", 0)
        edit = 1 <= r <= count                 # 없는 번호는 새 프레임이다(kitty 가 끝으로 당긴다)
        if edit:
            canvas = bytearray(self._pixels(img, r))
        else:
            if count >= MAX_FRAMES:
                raise GfxError("ENOSPC", "too many animation frames")
            c = keys.get("c", 0)
            if c > count:
                raise GfxError("EINVAL", "no such base frame")
            canvas = bytearray(self._pixels(img, c)) if c else _fill(W, H, keys.get("Y", 0))
        _blit(canvas, W, H, data, w, _BPP[fmt], 0, 0, keys.get("x", 0), keys.get("y", 0), w, h,
              blend=keys.get("X", 0) != 1)
        z = keys.get("z", 0)
        anim = self._anim(img)
        if edit:
            self._set_frame(layer, img, r, bytes(canvas))
            if z:
                anim.gaps[r - 1] = max(z, 0)
        else:
            self._make_room(len(canvas), layer, img.id)
            anim.frames.append(Image(img.id, img.number, 32, W, H, bytes(canvas)))
            anim.gaps.append(max(z, 0) if z else DEFAULT_GAP)
            self.used += len(canvas)
        layer.images.move_to_end(img.id)       # LRU: 프레임을 받은 그림은 최근에 쓴 것
        self._respond(keys, None, img)

    def _control(self, keys: dict, ctx: Ctx) -> None:
        """``a=a`` — 상태·반복·간격·지금 프레임. 성공엔 답하지 않는다(kitty). 없는 프레임 번호는
        조용히 무시한다(kitty ``handle_animation_control_command``)."""
        img = self._anim_target(self.layer(ctx.alt), keys)
        if img.indexed:
            return
        anim = self._anim(img)
        s = keys.get("s", 0)
        if s in (1, 2, 3):
            if s != 1 and anim.state in (0, 1):
                anim.shown_at = self.clock()   # 멈춤 → 재생·로딩: 지금 프레임은 지금부터 보인다(kitty)
            anim.state = s
            anim.loop = 0
        r, z = keys.get("r", 0), keys.get("z", 0)
        if z and 1 <= r <= anim.count:
            anim.gaps[r - 1] = max(z, 0)
        v = keys.get("v", 0)
        if v:
            anim.max_loops = v - 1
        c = keys.get("c", 0)
        if 1 <= c <= anim.count:
            anim.current = c
            anim.shown_at = self.clock()

    # ── 자동 재생(서버 ``AnimTimer`` 가 부른다 · 모듈 docstring ★ 자동 재생) ──
    def _playing(self, alt: bool):
        """그 층에서 자동 재생할 그림들 — 최근에 쓴 것부터. 배치(보통·가상)가 없는 그림은 안
        그려지므로 빠진다(kitty ``is_drawn``)."""
        layer = self.layer(alt)
        if not self.has_anim:
            return
        drawn = None
        for img in reversed(layer.images.values()):
            a = img.anim
            if a is None or not a.running():
                continue
            if drawn is None:
                drawn = {p.image_id for p in layer.placements} | {k[0] for k in layer.virtual}
            if img.id in drawn:
                yield img

    def anim_live(self, alt: bool) -> bool:
        """그 층에 자동 재생할 그림이 있나(시간은 안 본다 — 안 보이는 패널을 계속 볼지 가른다)."""
        return next(self._playing(alt), None) is not None

    def anim_step(self, alt: bool, now: float, budget: list) -> tuple:
        """자동 재생 한 걸음 → ``(바뀌었나, 다음 차례까지 초 | None)``. None = 이 층에 더 돌릴 것이 없다
        (로딩이 마지막 프레임에서 기다림 · 반복을 다 돎 · 정지 — 다시 깨우는 것은 앱의 다음 APC 다).

        차례가 온 그림(``now ≥ shown_at + 간격``)은 **한 프레임만** 넘긴다 — 늦게 깨어도 밀린 프레임을
        몰아 넘기지 않는다(kitty 와 같다 · 안 보이던 패널이 돌아와도 폭주 없음). ``shown_at`` 은 넘긴
        시각으로 다시 선다. ``budget`` = ``[남은 그림 수]`` — 서버 전체가 한 목록을 나눠 쓴다
        (``MAX_LIVE_ANIMS``). 차례를 못 받은 그림은 넘기지 않고 ``ANIM_IDLE_POLL`` 뒤에 다시 본다.
        프레임이 바뀌면 와이어의 그 배치 ``hash`` 가 바뀐다(``Image.shown``) — 서버 flush 가 패널이
        dirty 하지 않아도 매 틱 배치를 견주므로(``serverio._append_img_frames``) 따로 깨울 것이 없다."""
        changed, nxt = False, None
        for img in self._playing(alt):
            if budget[0] <= 0:
                nxt = ANIM_IDLE_POLL if nxt is None else min(nxt, ANIM_IDLE_POLL)
                break
            budget[0] -= 1
            a = img.anim
            if now >= a.shown_at + _gap_s(a.gaps[a.current - 1]):
                k = a.advance()
                if k is None:
                    continue                     # 로딩 끝·반복 다함 — 이 그림은 여기서 멈춘다
                if k != a.current:
                    a.current = k
                    changed = True
                a.shown_at = now
            wait = max(0.0, a.shown_at + _gap_s(a.gaps[a.current - 1]) - now)
            nxt = wait if nxt is None else min(nxt, wait)
        return changed, nxt

    def _compose(self, keys: dict, ctx: Ctx) -> None:
        """``a=c`` — ``r`` 프레임의 사각형을 ``c`` 프레임에 섞는다(오류는 kitty ``handle_compose_command``
        와 같은 errno)."""
        layer = self.layer(ctx.alt)
        img = self._anim_target(layer, keys)
        if img.indexed:
            raise GfxError("EINVAL", "composition is not supported for indexed color images")
        count = img.anim.count if img.anim is not None else 1
        r, c = keys.get("r", 0), keys.get("c", 0)
        if not 1 <= r <= count:
            raise GfxError("ENOENT", "no such source frame")
        if not 1 <= c <= count:
            raise GfxError("ENOENT", "no such destination frame")
        W, H = img.width, img.height
        w, h = keys.get("w", 0) or W, keys.get("h", 0) or H
        dx, dy, sx, sy = keys.get("x", 0), keys.get("y", 0), keys.get("X", 0), keys.get("Y", 0)
        if dx + w > W or dy + h > H:
            raise GfxError("EINVAL", "the destination rectangle is out of bounds")
        if sx + w > W or sy + h > H:
            raise GfxError("EINVAL", "the source rectangle is out of bounds")
        if r == c and dx < sx + w and sx < dx + w and dy < sy + h and sy < dy + h:
            raise GfxError("EINVAL", "source and destination rectangles overlap in one frame")
        src = self._pixels(img, r)
        dst = bytearray(src if r == c else self._pixels(img, c))
        _blit(dst, W, H, src, W, 4, sx, sy, dx, dy, w, h, blend=keys.get("C", 0) != 1)
        self._set_frame(layer, img, c, bytes(dst))
        layer.images.move_to_end(img.id)
        self._respond(keys, None, img)

    # ── sixel(S4 · ``sixelgfx`` 가 푼 RGBA 를 같은 저장소·배치 목록에) ──
    def put_sixel(self, w: int, h: int, data: bytes, ctx: Ctx, clip_rows: int = 0) -> tuple:
        """sixel 그림 한 장을 저장하고 ``ctx`` 의 커서 자리에 놓는다 → (cols, rows).

        포맷은 RGBA(``f=32``)라 와이어·GUI·영속은 kitty 그림과 한 길이다. 차이 셋:
          · id 는 늘 우리가 붙인다(앱이 다시 부를 수 없다) — 그래서 **배치가 다 사라진 sixel 그림은
            쓰레기**다. 다음 sixel 이 올 때 그 층에서 치운다(``_gc_sixel``).
          · 새 배치가 **완전히 덮는** 옛 sixel 배치는 지운다 — 같은 자리를 다시 그리는 앱(진행 막대·
            ``lsix`` 재실행·alt 화면 다시 그리기)이 배치를 쌓지 않게. kitty 배치는 건드리지 않는다.
          · ``clip_rows`` > 0 (DECSDM — 스크롤 없는 모드)이면 그림을 그 줄 수에서 자른다.
        응답은 없다(sixel 에는 응답 통로가 없다). 상한은 ``_store`` 와 같다(GfxError)."""
        layer = self.layer(ctx.alt)
        self._gc_sixel(layer)                 # 쓰레기를 먼저 놓아야 예산(패널·전체)이 새 그림을 받는다
        img = self._store({}, 32, w, h, data, ctx.alt)
        img.sixel = True
        cw, ch = self.cell_px()
        cols = max(1, -(-w // cw))
        rows = max(1, -(-h // ch))
        sh = h
        if clip_rows > 0 and rows > clip_rows:
            rows, sh = clip_rows, min(h, clip_rows * ch)
        if cols > MAX_CELLS or rows > MAX_CELLS:
            self._free(layer, img.id)
            raise GfxError("EINVAL", "placement too large")
        top, left = ctx.scrolled + ctx.y, ctx.x

        def covered(p: Placement) -> bool:
            old = layer.images.get(p.image_id)
            return (not p.parent and old is not None and old.sixel and left <= p.col
                    and p.col + p.cols <= left + cols and top <= p.abs_row
                    and p.abs_row + p.rows <= top + rows)

        layer.placements = [p for p in layer.placements if not covered(p)]
        layer.placements.append(Placement(
            image_id=img.id, pid=0, abs_row=top, col=left, cols=cols, rows=rows,
            src=(0, 0, w, sh), uid=self._new_uid()))
        if len(layer.placements) > MAX_PLACEMENTS:
            del layer.placements[0]
        self._after_drop(layer)
        return cols, rows

    def _gc_sixel(self, layer: _Layer) -> None:
        """배치가 하나도 안 남은 sixel 그림을 놓는다(``put_sixel`` docstring)."""
        live = {p.image_id for p in layer.placements}
        for iid in [i for i, img in layer.images.items() if img.sixel and i not in live]:
            self._free(layer, iid)

    # ── 삭제 ──
    def _delete(self, keys: dict, ctx: Ctx) -> None:
        what = keys.get("d", "a")
        layer = self.layer(ctx.alt)
        lower = what.lower()
        free_data = what.isupper()

        if lower not in _DELETE_MODES:
            raise GfxError("EINVAL", "unsupported delete")
        if lower == "f":
            self._delete_frame(layer, keys, free_data)
            return
        idx = self._index(layer) if self._has_relative(layer) else None

        def hits(p: Placement) -> bool:
            if lower not in "inzr":
                # 자리로 고르는 삭제 — 상대 배치는 부모 자리 + 오프셋에서 잰다(가상 뿌리면 자리 없음).
                at = self._anchor(idx, p)
                if at is None:
                    return False
                row, pcol = at[0] - ctx.scrolled, at[1]
            if lower == "a":
                return row + p.rows > 0 and row < ctx.lines        # 화면에 보이는 것
            if lower == "i":
                return (p.image_id == keys.get("i", 0)
                        and (not keys.get("p") or p.pid == keys["p"]))
            if lower == "n":
                img = self._find(layer, {"I": keys.get("I", 0)})
                return img is not None and p.image_id == img.id and (
                    not keys.get("p") or p.pid == keys["p"])
            if lower in ("c", "p"):
                cx, cy = ((ctx.x, ctx.y) if lower == "c"
                          else (keys.get("x", 1) - 1, keys.get("y", 1) - 1))
                hit = pcol <= cx < pcol + p.cols and row <= cy < row + p.rows
                if lower == "p" and "z" in keys:
                    hit = hit and p.z == keys["z"]
                return hit
            if lower == "x":
                cx = keys.get("x", 1) - 1
                return pcol <= cx < pcol + p.cols
            if lower == "y":
                cy = keys.get("y", 1) - 1
                return row <= cy < row + p.rows
            if lower == "z":
                return p.z == keys.get("z", 0)
            if lower == "r":
                return keys.get("x", 0) <= p.image_id <= keys.get("y", 0)
            return False

        gone = {p.image_id for p in layer.placements if hits(p)}
        layer.placements = [p for p in layer.placements if not hits(p)]
        if lower in "inr":
            # 가상 배치는 화면 자리가 없어 id 로 고르는 삭제만 닿는다(모듈 docstring ★ 플레이스홀더).
            def vhits(k: tuple) -> bool:
                iid, pid = k
                if lower == "r":
                    return keys.get("x", 0) <= iid <= keys.get("y", 0)
                if lower == "i":
                    want = keys.get("i", 0)
                else:
                    img = self._find(layer, {"I": keys.get("I", 0)})
                    want = img.id if img is not None else 0
                return iid == want and (not keys.get("p") or pid == keys["p"])
            for k in [k for k in layer.virtual if vhits(k)]:
                del layer.virtual[k]
                gone.add(k[0])
        if free_data:
            # 대문자 = 배치가 하나도 안 남은 그림의 데이터까지 놓는다. d=I/N 은 배치가 없어도 놓는다.
            if lower == "i" and keys.get("i") in layer.images:
                gone.add(keys["i"])
            if lower == "n":
                img = self._find(layer, {"I": keys.get("I", 0)})
                if img is not None:
                    gone.add(img.id)
            still = ({p.image_id for p in layer.placements}
                     | {k[0] for k in layer.virtual})
            for iid in gone - still:
                self._free(layer, iid)
        # 지운 배치의 자식(상대 배치)도 지우고(스펙), 배치를 잃은 sixel 그림도 놓는다.
        self._after_drop(layer)

    def _delete_frame(self, layer: _Layer, keys: dict, whole: bool) -> None:
        """``d=f``/``d=F`` — ``r`` 번 프레임을 지운다(모듈 docstring ★ 프레임 지우기 · kitty
        ``handle_delete_frame_command``). 답하지 않는다. ``whole`` = ``F`` — 뿌리뿐인 그림이면 그림을 지운다."""
        img = self._find(layer, keys) if (keys.get("i") or keys.get("I")) else None
        if img is None or img.sixel:
            return                                # kitty: 로그만(REPORT_ERROR) — 삭제엔 답이 없다
        a = img.anim
        if a is None or not a.frames:
            if whole:
                self._free(layer, img.id)
                self._after_drop(layer)           # 그 그림을 부모로 둔 상대 배치도 함께(kitty remove_image)
            return
        k = min(a.count, keys.get("r", 0)) or 1   # kitty: MIN(extra+1, r) · 0 이면 뿌리
        before = img.held
        if k == 1:
            root = a.frames.pop(0)                # 2 번이 새 뿌리 — 같은 id·크기의 RGBA 한 장
            root.anim = a
            layer.images[img.id] = root           # 자리(LRU 순서)는 그대로
            img = root
        else:
            del a.frames[k - 2]
        del a.gaps[k - 1]
        self.used += img.held - before            # 지운 프레임의 바이트만큼 준다
        cur = a.current
        if cur > a.count:                         # 끝을 넘었다 → 마지막으로(kitty 순서 그대로)
            a.current = a.count
            a.shown_at = self.clock()
        elif cur > k:
            a.current = cur - 1                   # 같은 그림이 한 칸 당겨졌다 — 보이는 그림은 그대로
        elif cur == k:
            a.shown_at = self.clock()             # 그 자리에 다음 프레임이 왔다 — 그 간격을 지금부터

    # ── 공개: 패널이 화면 사건을 알린다 ──
    def prune(self, alt: bool, scrolled: int, history_len: int) -> int:
        """스크롤백 보관 한도 밖으로 **완전히** 밀려난 배치를 해제한다(돌려준 값 = 버린 수).
        alt 화면은 스크롤백이 없으므로 history_len=0 으로 부른다."""
        layer = self.layer(alt)
        floor = scrolled - history_len
        # 상대 배치는 자기 자리가 없다 — 부모가 밀려나면 ``_after_drop`` 이 함께 치운다.
        keep = [p for p in layer.placements if p.parent or p.abs_row + p.rows > floor]
        dropped = len(layer.placements) - len(keep)
        if dropped:
            layer.placements = keep
            self._after_drop(layer)
        return dropped

    def scroll_down(self, alt: bool, scrolled: int, top: int, bottom: int, n: int) -> int:
        """역스크롤(RI 가 영역 맨 윗줄에서 · SD) — 영역 ``[top, bottom]``(화면 줄) 안에 앵커가 있는
        배치를 ``n`` 줄 내리고, 앵커가 영역 아래로 나간 배치는 버린다(돌려준 값 = 버린 수).
        카운터는 단조 증가라 건드리지 않는다(모듈 docstring ★ 역스크롤). sixel 은 글이 갈라지면
        버린다(``_shift_region``)."""
        if n <= 0:
            return 0
        return self._shift_region(alt, scrolled, top, bottom, n)

    def scroll_up_region(self, alt: bool, scrolled: int, top: int, bottom: int, n: int) -> int:
        """영역 안 위로 밀기 중 **카운터가 안 느는** 것(DL — 커서 줄부터 영역 바닥까지가 ``n`` 줄
        올라간다) — 영역 ``[top, bottom]``(화면 줄) 안에 앵커가 있는 배치를 ``n`` 줄 올리고, 앵커가
        영역 위로 나간 배치는 버린다(돌려준 값 = 버린 수). ``scroll_down`` 의 거울."""
        if n <= 0:
            return 0
        return self._shift_region(alt, scrolled, top, bottom, -n)

    def region_scroll_up(self, alt: bool, scrolled: int, top: int, bottom: int, n: int) -> int:
        """**화면 전체가 아닌** 영역 ``[top, bottom]`` 이 위로 ``n`` 줄 스크롤했다(LF·SU — 카운터는
        이미 ``n`` 늘어 ``scrolled`` 다). 카운터만으로는 «모든 줄이 올라갔다» 가 되므로 고친다
        (모듈 docstring ★ 부분 영역 스크롤 · 돌려준 값 = 버린 수):

        · 앵커가 영역 밖 화면 줄(위 ``[0, top)`` · 아래 ``(bottom, …)``) → 제자리(``abs_row += n``).
        · 앵커가 스크롤백 → 그대로(스크롤백 끝에 ``n`` 줄이 붙어 함께 올라간다).
        · 앵커가 영역 안 → 그대로(글과 함께 올라간다). 영역 위로 나가면 ``top > 0`` 일 때 버린다 —
          그 글은 스크롤백으로 갔지만 화면 줄 ``[0, top)`` 이 사이에 끼어 자리를 이을 수 없다(kitty
          margins 스크롤도 버린다). ``top == 0`` 이면 스크롤백과 이어지므로 그대로 간다.
        · **sixel** 은 그림이 걸친 줄이 한 덩어리로 움직이지 않으면(위 둘 중 갈라짐) 버린다.
        · 상대 배치는 부모를 따른다(건너뜀)."""
        if n <= 0:
            return 0
        layer = self.layer(alt)
        if not layer.placements:
            return 0
        before = scrolled - n
        keep = []
        for p in layer.placements:
            if p.parent:
                keep.append(p)
                continue
            row = p.abs_row - before
            last = row + p.rows - 1
            img = layer.images.get(p.image_id)
            if img is not None and img.sixel:
                static = (0 <= row and last < top) or row > bottom
                moving = (last <= bottom if top == 0 else
                          last < 0 or (top <= row - n and last <= bottom))
                if static:
                    p.abs_row += n
                elif not moving:
                    continue                                    # sixel 아래 글이 갈라진다
                keep.append(p)
                continue
            if 0 <= row < top or row > bottom:
                p.abs_row += n                                  # 영역 밖 — 제자리
            elif top > 0 and top <= row < top + n:
                continue                                        # 영역 위로 나갔다
            keep.append(p)
        dropped = len(layer.placements) - len(keep)
        layer.placements = keep
        if dropped:
            self._after_drop(layer)
        return dropped

    def _shift_region(self, alt: bool, scrolled: int, top: int, bottom: int, d: int) -> int:
        """화면 줄 ``[top, bottom]`` 의 글이 ``d`` 줄(양수 = 아래) 밀릴 때 배치를 함께 옮긴다.

        · 앵커가 범위 안 → ``d`` 만큼 옮기고, 앵커가 범위를 떠나면 버린다(kitty·sixel 공통).
        · 범위에 걸치지 않는 배치는 그대로다.
        · **sixel** 은 범위에 걸치되 통째로 들지 않으면(앵커가 범위 위 · 꼬리가 범위 밖 · 밀린 뒤
          꼬리가 바닥을 넘음) 그 아래 글의 일부만 움직이므로 버린다(모듈 docstring ★ IL/DL ·
          tmux 는 그 범위의 그림을 지운다). kitty 배치는 앵커만 본다(종전 규칙).
        돌려준 값 = 버린 수."""
        layer = self.layer(alt)
        if not layer.placements:
            return 0
        keep = []
        for p in layer.placements:
            row = p.screen_row(scrolled)
            last = row + p.rows - 1
            if p.parent or last < top or row > bottom:
                keep.append(p)                          # 범위에 안 걸친다 · 상대 배치는 부모를 따른다
                continue
            inside = top <= row
            if inside and not top <= row + d <= bottom:
                continue                                # 앵커가 범위를 떠났다
            img = layer.images.get(p.image_id)
            if (img is not None and img.sixel
                    and not (inside and last + max(d, 0) <= bottom)):
                continue                                # sixel 아래 글이 갈라진다
            if inside:
                p.abs_row += d
            keep.append(p)
        dropped = len(layer.placements) - len(keep)
        layer.placements = keep
        if dropped:
            self._after_drop(layer)
        return dropped

    def has_sixel(self, alt: bool) -> bool:
        layer = self.layer(alt)
        for p in layer.placements:
            img = layer.images.get(p.image_id)
            if img is not None and img.sixel:
                return True
        return False

    def clear_sixel_area(self, alt: bool, r0: int, r1: int, c0: int, c1: int) -> bool:
        """글·지우기가 덮은 사각형(절대 줄 ``[r0, r1)`` × 열 ``[c0, c1)``)에 걸친 **sixel** 배치를
        통째로 버린다(tmux ``image_check_area`` · kitty 배치는 그대로). 돌려준 값 = 이 층에 sixel
        배치가 아직 남았나(패널이 훅을 거둘지 정한다)."""
        layer = self.layer(alt)
        if r1 <= r0 or c1 <= c0:
            return self.has_sixel(alt)
        keep, left = [], False
        for p in layer.placements:
            img = layer.images.get(p.image_id)
            if img is not None and img.sixel and not p.parent:
                if (p.abs_row < r1 and r0 < p.abs_row + p.rows
                        and p.col < c1 and c0 < p.col + p.cols):
                    continue
                left = True
            keep.append(p)
        if len(keep) != len(layer.placements):
            layer.placements = keep
            self._after_drop(layer)
        return left

    def clear_display(self, alt: bool, scrolled: int, lines: int, history: bool = False) -> None:
        """ED 2(화면 지우기) — 보이는 배치를 지운다. ``history=True``(ED 3)면 스크롤백 위의
        배치까지 지운다. 그림 데이터는 남는다(kitty — 다시 ``a=p`` 할 수 있다) — 단 sixel 그림(앱이
        다시 부를 id 가 없다)과 부모를 따라 사라진 상대 배치의 외톨이 그림은 놓는다(``_after_drop``)."""
        layer = self.layer(alt)
        idx = self._index(layer) if self._has_relative(layer) else None

        def gone(p: Placement) -> bool:
            at = self._anchor(idx, p)
            if at is None:
                return False                    # 가상 배치가 뿌리인 상대 배치 — 화면 자리가 없다
            row = at[0] - scrolled
            if history and row < lines:
                return True
            return row + p.rows > 0 and row < lines

        keep = [p for p in layer.placements if not gone(p)]
        if len(keep) != len(layer.placements):
            layer.placements = keep
            # 지운 배치의 자식과, 배치를 잃은 sixel 그림(앱이 다시 부를 id 가 없다)을 치운다.
            self._after_drop(layer)

    def drop_alt(self) -> None:
        """alt 화면에 들어가거나 떠날 때 — alt 층 전체(그림·배치)를 버린다."""
        for iid in list(self.alt.images):
            self._free(self.alt, iid)
        self.alt.placements = []
        self.alt.virtual.clear()
        if self.pending is not None and self.pending.alt:
            self.pending = None

    def reset(self) -> None:
        """RIS — 전부 버린다."""
        for layer in (self.main, self.alt):
            for iid in list(layer.images):
                self._free(layer, iid)
            layer.placements = []
            layer.virtual.clear()
        self.pending = None
        self.has_anim = False

    close = reset         # 패널이 닫힐 때 — 공유 예산을 돌려준다

    # ── 공개: 서버 재시작 영속(S3) ──
    def export_state(self, scrolled: dict, budget: list) -> Optional[dict]:
        """세션유지 재시작(``serverpersist._resume_payload``)에 실을 그림 상태.

        ``scrolled`` = ``{"main": n, "alt": m}`` 각 화면의 지금 스크롤 카운터(``alt`` 키가 없으면
        alt 층은 안 싣는다 — alt 를 떠나 있으면 그 층은 이미 비었다). ``budget`` = ``[남은 바이트]``
        — 서버 전체가 한 목록을 나눠 쓴다(``PERSIST_MAX_BYTES``). 그림은 **최근에 쓴 것부터**
        담고, 남은 예산에 안 드는 그림과 그 배치는 버린다(재시작 뒤 사라진다 — 조용한 손실이 아니라
        상한이다: 모듈 docstring §재시작 영속).

        배치의 줄은 **화면 기준**(``abs_row - scrolled`` · 음수 = 스크롤백)으로 싣는다. 복원은
        스크롤백 + 화면 글을 같은 줄 수로 다시 피드하므로 화면 기준 줄이 같은 글을 가리킨다 —
        카운터 값 자체는 새 서버에서 달라도 된다. 실을 것이 없으면 None."""
        out = {}
        for name in ("main", "alt"):
            if name not in scrolled:
                continue
            layer = self.layer(name == "alt")
            base = scrolled[name]
            imgs, kept = [], set()
            for img in reversed(list(layer.images.values())):   # 최근에 쓴 것부터
                # 애니메이션은 프레임까지(``held``) 예산에 들면 통째로, 아니면 뿌리 프레임만 싣는다.
                full = img.anim is not None and bool(img.anim.frames) and img.held <= budget[0]
                cost = img.held if full else img.nbytes
                if cost > budget[0]:
                    continue
                budget[0] -= cost
                kept.add(img.id)
                imgs.append({"id": img.id, "number": img.number, "fmt": img.fmt,
                             "w": img.width, "h": img.height,
                             "data": binascii.b2a_base64(img.data, newline=False)
                             .decode("ascii"), **({"sixel": 1} if img.sixel else {}),
                             **({"indexed": 1} if img.indexed else {}),
                             **({"anim": _export_anim(img.anim)} if full else {})})
            if not imgs:
                continue
            imgs.reverse()                                       # LRU 차례(뒤 = 최근)를 되살린다
            # 상대 배치는 uid 고리(``parent``)와 오프셋을 싣는다 — 부모가 예산 밖으로 빠졌으면 복원의
            # ``_sweep`` 이 그 자식을 함께 버린다(평소 «부모가 사라지면 자식도» 와 같다).
            places = [{"image_id": p.image_id, "pid": p.pid, "srow": p.abs_row - base,
                       "col": p.col, "cols": p.cols, "rows": p.rows, "z": p.z,
                       "x": p.x_off, "y": p.y_off, "src": list(p.src), "uid": p.uid,
                       **({"parent": p.parent, "h": p.rel[0], "v": p.rel[1]}
                          if p.parent else {})}
                      for p in layer.placements if p.image_id in kept]
            virtual = [{"image_id": v.image_id, "pid": v.pid, "cols": v.cols, "rows": v.rows,
                        "z": v.z, "src": list(v.src), "uid": v.uid}
                       for v in layer.virtual.values() if v.image_id in kept]
            out[name] = {"images": imgs, "placements": places,
                         **({"virtual": virtual} if virtual else {})}
        return out or None

    def restore_state(self, d, scrolled: dict) -> int:
        """``export_state`` 가 만든 값을 되살린다 — 돌려준 값 = 되살린 그림 수.

        상태 파일은 0600 이지만 **바깥에서 온 값처럼** 검증한다(``serverpersist`` 의 fd/pid 의미검증과
        같은 심층방어): 포맷·크기·바이트 길이(PNG 는 ``png_size`` 구조 검증)·상한·패널/전체 예산을
        평소 저장 경로와 같은 규칙으로 다시 재고, 틀린 항목은 **그 항목만** 건너뛴다."""
        if not isinstance(d, dict):
            return 0
        n = 0
        seen = {p.uid for lyr in (self.main, self.alt) for p in lyr.placements}
        seen |= {v.uid for lyr in (self.main, self.alt) for v in lyr.virtual.values()}

        def take_uid(obj) -> bool:
            """복원한 배치의 uid — 파일의 값을 그대로 쓴다(상대 배치의 고리가 그것을 가리킨다).
            없으면(옛 파일) 새로 붙이고, 겹치면 그 항목을 버린다."""
            if not obj.uid:
                obj.uid = self._new_uid()
            elif obj.uid in seen:
                return False
            seen.add(obj.uid)
            self._next_uid = max(self._next_uid, obj.uid + 1)
            return True

        for name in ("main", "alt"):
            sub = d.get(name)
            if name not in scrolled or not isinstance(sub, dict):
                continue
            layer = self.layer(name == "alt")
            for it in sub.get("images") or ():
                img = _restored_image(it)
                if (img is None or img.id in self.main.images or img.id in self.alt.images
                        or self.used + img.nbytes > self.pane_limit
                        or self._count() >= MAX_IMAGES or not self.budget.allows(img.nbytes)):
                    continue
                if "anim" in it and not img.indexed:  # 틀리거나 예산에 안 들면 뿌리만 산다
                    room = min(self.pane_limit - self.used,
                               self.budget.limit - self.budget.used) - img.nbytes
                    anim = _restored_anim(it["anim"], img, room)
                    if anim is not None:
                        anim.shown_at = self.clock()
                        img.anim = anim
                        self.has_anim = True
                layer.images[img.id] = img
                self.used += img.held
                if img.id >= 1 << 24:
                    self._next_auto = max(self._next_auto, min(img.id + 1, _MAX_U32))
                n += 1
            base = scrolled[name]
            for it in sub.get("placements") or ():
                p = _restored_placement(it, base)
                if p is not None and p.image_id in layer.images and take_uid(p):
                    layer.placements.append(p)
            del layer.placements[:-MAX_PLACEMENTS]
            for it in sub.get("virtual") or ():
                v = _restored_virtual(it)
                img = layer.images.get(v.image_id) if v is not None else None
                if img is None or v.src[0] + v.src[2] > img.width or v.src[1] + v.src[3] > img.height:
                    continue
                if not take_uid(v):
                    continue
                layer.virtual[(v.image_id, v.pid)] = v
            while len(layer.virtual) > MAX_PLACEMENTS:
                del layer.virtual[next(iter(layer.virtual))]
            # 고리가 끊긴(부모가 예산 밖으로 빠졌거나 변조된 · 고리를 이룬) 상대 배치를 버린다.
            self._sweep(layer)
        return n

    # ── 응답 ──
    def _respond(self, keys: dict, err: Optional[GfxError], img: Optional[Image] = None,
                 extra: str = "") -> None:
        """스펙: ``i``/``I`` 가 있을 때만 답한다. ``q=1`` 은 OK 를, ``q=2`` 는 전부 끈다. ``extra`` =
        머리 뒤에 붙일 키(``,e=T,…`` — 기능 질의 · ``feature_keys`` 가 우리가 만든 고정 형식으로 짓는다)."""
        if self.reply is None:
            return
        iid, number = keys.get("i", 0), keys.get("I", 0)
        if not iid and not number:
            return
        q = keys.get("q", 0)
        if q >= 2 or (err is None and q == 1):
            return
        if img is not None and not iid:
            iid = img.id                      # I= 전송이면 우리가 붙인 id 를 알려 준다
        head = []
        if iid:
            head.append("i=%d" % iid)
        if number:
            head.append("I=%d" % number)
        if keys.get("p"):
            head.append("p=%d" % keys["p"])
        msg = "OK" if err is None else "%s:%s" % (err.code, err.msg)
        self.reply("\x1b_G%s%s;%s\x1b\\" % (",".join(head), extra, msg))


class AnimTimer:
    """자동 재생 시계(모듈 docstring ★ 자동 재생) — 서버 전체에 **하나**, 타이머 핸들도 **하나**다.

    루프에 묶이지 않는다: ``call_later(초, fn) → 핸들(.cancel())`` · ``scope() → (살아 있는 패널 id
    집합, 보이는 패널 id 집합)`` · ``clock()`` 을 받는다(서버 = ``loop.call_later`` · ``time.monotonic`` ·
    시험 = 가짜 시계). 패널은 ``wake(pane)`` 로 들어오고(``Pane._on_apc`` — 애니메이션 명령·프레임·배치가
    올 때), 다음 경우에 **스스로 빠진다** — 그래서 따로 «해제» 를 부를 자리가 없다(누수 없음):
    · 패널이 트리에서 사라졌다(``scope`` 의 살아 있는 집합에 없음) · 엔진이 사라졌다(``pane.gfx`` 없음)
    · 그 패널에 더 돌릴 그림이 없다(``anim_step``/``anim_live`` 가 None·거짓).
    빈 시계는 타이머를 걸지 않는다. 상한: 깨어나는 간격 ≥ ``MIN_ANIM_GAP``(ms · 프레임 수와 무관하게
    루프를 초당 50번 넘게 안 깨운다) · 한 번에 넘기는 그림 ``MAX_LIVE_ANIMS``(서버 전체) · 안 보이는
    패널(그림을 그릴 클라가 그 패널을 안 보고 있다)은 넘기지 않고 ``ANIM_IDLE_POLL`` 마다 다시 본다."""

    def __init__(self, call_later: Callable, scope: Callable[[], tuple],
                 clock: Callable[[], float] = time.monotonic,
                 on_change: Optional[Callable] = None) -> None:
        self._call_later = call_later
        self._scope = scope
        self.clock = clock
        self.on_change = on_change
        self._panes: dict = {}        # id(pane) → pane(강한 참조 — 다음 차례에 살아 있나를 보고 놓는다)
        self._handle = None
        self._due = 0.0               # 걸린 타이머가 깨는 시각(clock)
        self._last: Optional[float] = None    # 마지막으로 깬 시각 — 하한의 기준

    @property
    def armed(self) -> bool:
        return self._handle is not None

    def __len__(self) -> int:
        return len(self._panes)

    def wake(self, pane) -> None:
        """그 패널을 보게 한다 — 걸린 타이머가 더 늦으면 당긴다(하한 안에서)."""
        self._panes[id(pane)] = pane
        now = self.clock()
        at = now if self._last is None else max(now, self._last + MIN_ANIM_GAP / 1000.0)
        if self._handle is not None:
            if self._due <= at:
                return
            self._handle.cancel()
        self._arm(at, now)

    def close(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        self._panes.clear()

    def _arm(self, at: float, now: float) -> None:
        self._due = at
        self._handle = self._call_later(max(0.0, at - now), self._fire)

    def _fire(self) -> None:
        self._handle = None
        now = self._last = self.clock()
        alive, visible = self._scope()
        budget = [MAX_LIVE_ANIMS]
        nxt = None
        for key, pane in list(self._panes.items()):
            eng = getattr(pane, "gfx", None)
            if key not in alive or eng is None:
                del self._panes[key]
                continue
            alt = bool(getattr(pane, "alt_active", False))
            if key in visible:
                changed, wait = eng.anim_step(alt, now, budget)
                if changed and self.on_change is not None:
                    self.on_change(pane)
            else:
                wait = ANIM_IDLE_POLL if eng.anim_live(alt) else None
            if wait is None:
                del self._panes[key]
                continue
            nxt = wait if nxt is None else min(nxt, wait)
        if nxt is not None:
            self._arm(now + max(nxt, MIN_ANIM_GAP / 1000.0), now)
