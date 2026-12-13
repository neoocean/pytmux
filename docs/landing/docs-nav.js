// pytmux 문서 영역(/docs) 공용 크롬 — 상단 내비 / 문서 목록 사이드바 / 푸터를 주입한다.
// 옛 GitHub 위키를 옮겨 온 쪽들이 쓴다(pytmux-957). guide-nav.js 와 같은 패턴이고, 각 쪽 <body> 의
// data-doc 속성으로 현재 쪽을 알아 목록에서 강조한다.
//
// innerHTML 에 넣는 문자열은 전부 아래 DOCS 카탈로그와 이 파일의 정적 마크업이다 — 사용자·네트워크
// 입력이 닿지 않는다. 쪽을 더하면 docs/<slug>.html 을 만들고 여기와 docs.html 목록에 한 줄씩 더한다.
(function () {
  var body = document.body;
  var cur = body.getAttribute('data-doc') || '';

  var DOCS = [
    { g: '소개 · 사용', d: [{ s: 'project-overview', n: '프로젝트 소개 (Project Overview)' }, { s: 'user-manual', n: '유저 매뉴얼' }, { s: 'screenshots', n: 'pytmux 화면 갤러리' }, { s: 'settings-popup', n: '설정 팝업 (:settings)' }, { s: 'single-session-model', n: '단일 세션 모델을 채용한 이유' }, { s: 'tmux-feature-comparison', n: 'tmux 기능 대비 pytmux 기능 제안' }] },
    { g: 'Claude Code 기능', d: [{ s: 'claude-code-plugins', n: 'Claude Code 기능' }, { s: 'dev-guide-claude-code', n: 'Dev Guide: claude-code 플러그인' }, { s: 'dev-guide-claude-prompt-history', n: '개발자 가이드 — claude-prompt-history 플러그인' }, { s: 'dev-guide-claude-resume', n: '개발자 가이드 — claude-resume 플러그인' }, { s: 'dev-guide-claude-disable-feedback', n: '개발 가이드: claude-disable-feedback 플러그인 (걷음)' }, { s: 'dev-guide-claude-token-usage-view', n: 'Dev Guide: claude-token-usage-view (은퇴)' }] },
    { g: '플랫폼 · 성능', d: [{ s: 'why-pytmux-on-windows', n: '왜 Windows에서 tmux 대신 pytmux인가' }, { s: 'platform-differences', n: 'macOS와 Windows 동작 차이' }, { s: 'performance-benchmarks', n: '퍼포먼스 벤치마크 보고서' }] },
    { g: '품질 · 보안', d: [{ s: 'code-review', n: '코드 리뷰 결과' }, { s: 'code-review-report', n: '코드 리뷰 보고서 (2026-06-20)' }, { s: 'security-audit', n: '보안 감사 결과 (Security Audit Results)' }] },
    { g: '리뷰 · 분석 보고서', d: [{ s: 'performance-review', n: '성능 리뷰 보고서' }, { s: 'feasibility-studies', n: '타당성 검토 모음 (Feasibility Studies)' }, { s: 'design-tradeoffs-and-investigations', n: '설계 트레이드오프와 조사' }] },
    { g: '연혁 · 기여', d: [{ s: 'development-history', n: '발전 과정 — 시작부터 지금까지' }, { s: 'contributing', n: '기여/작업 규칙 (pytmux)' }] },
    { g: '옛 플러그인 기록(역사)', d: [{ s: 'plugin-system', n: '플러그인 시스템 소개' }, { s: 'plugin-authoring-guide', n: '플러그인 제작 심층 가이드' }] }
  ];

  // ── 상단 내비 (사이트 공통) ──
  var nav = document.createElement('nav');
  nav.className = 'nav';
  nav.innerHTML =
    '<div class="nav-inner">' +
    '<a class="brand" href="/" style="text-decoration:none"><img class="brand-icon" src="/image/pytmux-icon-64.png" alt="" width="22" height="22">pytmux</a>' +
    '<div class="nav-links">' +
    '<a href="/">홈</a>' +
    '<a href="/guide">가이드</a>' +
    '<a href="/docs">문서</a>' +
    '<a href="/changes">최근 수정사항</a>' +
    '<a class="gh" href="https://github.com/neoocean/pytmux" target="_blank" rel="noopener">GitHub ↗</a>' +
    '</div></div>';
  body.insertBefore(nav, body.firstChild);

  // ── 문서 목록 사이드바 (묶음별 · 현재 강조) ──
  var toc = document.querySelector('.toc');
  if (toc) {
    var html = '<h4>문서</h4><a' + (cur === '' ? ' class="active"' : '') + ' href="/docs"><span class="num">☰</span>문서 목록</a>';
    for (var i = 0; i < DOCS.length; i++) {
      html += '<h4 class="toc-group">' + DOCS[i].g + '</h4>';
      for (var j = 0; j < DOCS[i].d.length; j++) {
        var d = DOCS[i].d[j];
        html += '<a' + (d.s === cur ? ' class="active"' : '') + ' href="/docs/' + d.s + '">' + d.n + '</a>';
      }
    }
    toc.innerHTML = html;
  }

  // ── 푸터 (사이트 공통) ──
  var foot = document.createElement('footer');
  foot.className = 'foot';
  foot.innerHTML =
    '<div class="wrap">' +
    '<div><a class="brand" href="/" style="text-decoration:none"><img class="brand-icon" src="/image/pytmux-icon-64.png" alt="" width="22" height="22">pytmux</a> &nbsp; — 문서</div>' +
    '<div class="foot-links">' +
    '<a href="/">홈</a> · ' +
    '<a href="/guide">가이드</a> · ' +
    '<a href="/docs">문서</a> · ' +
    '<a href="/changes">최근 수정사항</a> · ' +
    '<a href="https://github.com/neoocean/pytmux" target="_blank" rel="noopener">GitHub</a> · ' +
    '<a href="mailto:me@woojinkim.org?subject=pytmux">me@woojinkim.org</a>' +
    '</div></div>';
  body.appendChild(foot);
})();
