<#
.SYNOPSIS
  GUI 창의 키→화면 지연을 **밖에서** 잰다 — SendInput 한 순간부터 그 글자가 화면(DWM 합성)에
  보인 순간까지. pytmux-887(E2 측정)의 Windows 하네스.

.DESCRIPTION
  ## 무엇을 재나 — 앱 안 표식(E2)과의 관계

  `debug-stats` 판의 «키→화면»(E2 · `base::diag::KeyEcho`)은 **앱 안** 시계다:
  `SessionView::handle_key` 가 패널로 키를 보낸 시각 → 그 뒤 처음 온 화면 갱신을 담은
  `render()` 까지. 그 판은 **중앙값과 p95 만** 보이고(표본은 최근 200개) p99 · 원표본은
  밖으로 안 나온다.

  이 스크립트는 그 구간을 **양쪽으로 감싸는** 구간을 잰다:

      SendInput ─┬─ OS 입력 큐 → winit → handle_key ─┐
                 │   [E2: handle_key → 서버 → pty → 셸 에코 → 서버 → GUI → render()]
                 └─ … → 레이아웃·페인트·GPU 제출·present → DWM 합성 → 이 스크립트의 BitBlt

  그래서 **키마다 «밖» ≥ E2** 이고, 분위도 그렇다(표본마다 지배하므로 분위마다 지배한다).
  즉 밖의 p50/p95/p99 가 목표 안이면 E2 도 목표 안이다 — 반대는 성립하지 않는다.
  디스플레이 주사(vsync 대기 · 패널 응답)는 둘 다 안 잡는다.

  ## 어떻게

  1. pid → 앱 창(`winlib.ps1` 한 벌), 전경으로 올린다. **키마다 — 치기 바로 앞에서 — 전경을
     다시 확인하고** 우리 창이 아니면 그 타를 안 친다(남의 창에 타이핑하지 않는다). 같은 상자의
     다른 일(병렬 테스트 스위트의 pythonw 서버 콘솔 등)이 전경을 잠깐 가져가면 지나가길 기다려
     되찾고 같은 타를 다시 친다(`MaxSteals` 넘으면 멈춘다). 재는 동안 전경이 넘어간 표본은
     «버림»으로 센다(그 픽셀 변화가 남의 창일 수 있다).
  2. 보정: 클라 영역 전체를 찍고 `x` 를 친 뒤 다시 찍어 **바뀐 칸의 상자**를, BS 로 지운 뒤
     다시 찍어 원상 복귀를 확인한다. 그 상자(+여백)만 이후 폴링한다(작을수록 BitBlt 가 싸다).
     상자가 크거나 입력 없이도 그 자리가 움직이면(깜빡임·시계) **재지 않고** 실패한다.
  3. 본 측정: `x` 와 BS 를 번갈아 N 타. 키마다 직전 그림을 떠 두고 → 시계 → SendInput(누름+뗌)
     → 그 상자를 BitBlt 로 연달아 떠서 처음 달라진 때를 잰다. 값 = 그 BitBlt 가 **끝난** 시각
     (보수 쪽). 폴링 한 바퀴의 길이가 해상도이고 요약에 함께 적는다.
     ⚠ **해상도는 합성 한 박자다**(실측 2026-12-10 · 60Hz): 화면 DC BitBlt 는 DWM 의 다음 합성을
     기다렸다 돌아와 한 바퀴가 ~18ms 로 고정된다. 그래서 값은 ~19ms · ~36ms · ~53ms 처럼
     **합성 박자로 계단**이 진다 — «그 글자를 처음 담은 합성이 몇 번째였나»로 읽는다(연속값 아님).
     키 사이 간격은 `-GapMinMs..-GapMaxMs` 에서 무작위로 뽑는다 — 33ms 퍼올림 박자·60Hz
     합성 박자와 위상이 잠기지 않게.
  4. CPU 부하를 `GetSystemTimes` 로 1초마다 떠서 런 동안의 평균·최댓값을 적는다(다른 일이
     같은 상자에서 돌면 값이 위로 치우친다 — 함께 적어야 읽을 수 있다).

  분위는 `base::diag::quantile` 과 같은 **가장 가까운 순위**(idx = ceil(n·q) − 1)다.

  ## ⛔ 격리 — 이 스크립트는 서버도 GUI 도 띄우지 않는다

  부르는 쪽이 `PYTMUX_HOME=<스크래치>`(+ 빈 `config` 파일 · `PYTMUX_CONFIG=<있는 빈 파일>`)로
  격리 서버와 GUI 를 띄우고 **그 GUI 의 pid** 를 준다(`client/CLAUDE.md` §「PYTMUX_HOME 격리」).
  라이브 GUI 의 pid 를 주면 사용자의 셸에 x/BS 400 타가 들어간다.
  패널의 셸은 유휴 프롬프트여야 한다(Windows 기본 = `COMSPEC` → cmd.exe).

  ## 앱 안 E2 판과 짝지어 읽기

  측정이 끝난 바로 뒤 `prefix :` → `debug-stats` 로 판을 열면 «키→화면 중앙값 · p95 (최근
  표본 200)» 이 **방금 친 N 타**다(보정 타 2개는 창 밖으로 밀려난다 — N ≥ 200 일 때).
  밖의 값에서 그 값을 빼면 «입력 전달 + 그리기·합성» 몫이 대략 나온다.

  ## 함정(실측 2026-12-10)

  - 판 열기: `send_chord_to_window.ps1 -Key b -Ctrl` → `-Key ";" -Shift` → `send_keys_to_window.ps1
    -Text "debug-stats`n"`. prefix 뒤 `:` 를 `-Text`(유니코드)로 넣으면 prefix 가 못 알아본다.
  - 판이 **안 열린 채로** 맨 Esc 를 보내지 말 것 — esc 모드에 들어가 다음 x 가 명령으로 먹힌다
    (보정이 «화면이 안 바뀌었다»로 떨어진다).
  - `winlib` 의 전경 승격이 ALT 를 누르면(전경 잠금 풀기) GUI 메뉴줄이 열린다 — 그 뒤 키는 메뉴로
    간다. 이 스크립트의 되찾기는 ALT 를 안 쓴다.
  - `-UnicodeChar` 로 넣은 글자는 GUI 안에서 `TypedCharacters` → `handle_typed` 길을 탄다(한글 IME
    확정과 같은 길). 가상키(기본)는 `handle_key` 길이다. pytmux-924(2026-12-11) 전에는 확정 글자 길에
    입력 빠른 길(pytmux-782)도 E2 표식도 없어 x p50 이 한 박자(≈33ms) 늦고 판 표본이 BS 몫만(200 타 →
    101) 셌다 — 이제 두 길이 같은 꼬리(`send_input_now`)를 탄다(실측 x p50 67.6 → 34.3 · 표본 200).
  - 보정이 «x 다음 BS 로 원상 복귀가 안 됐다» · «입력 없이도 화면이 움직인다» 로 되풀이 떨어지는데
    판은 유휴로 보이면, 창 자리를 옮겨 본다(2026-12-11 실측: 클라 맨 위 2px · 오른쪽 끝 근처의 10px 이
    창과 무관하게 깜빡였고 창을 (120,120)으로 옮기자 바로 섰다 — 원인은 못 갈랐다).

  ## macOS

  이 파일은 Windows 전용이다(SendInput · 화면 DC). 맥에서 같은 것을 하려면 키 주입은
  `send_keys_mac.sh`(System Events) 쪽, 화면은 화면 기록 권한이 있는 셸에서
  `CGDisplayStream`/`ScreenCaptureKit` 폴링이 필요하다 — 아직 없다(pytmux-887 의 맥 절반).
  그때까지 맥은 앱 안 `debug-stats` 판(중앙값·p95)을 사람이 읽는다.

.PARAMETER ProcessId
  격리해서 띄운 pytmux-gui 의 pid.

.PARAMETER Count
  본 측정 타수(기본 200 · pytmux-887 이 요구하는 N).

.PARAMETER GapMinMs / GapMaxMs
  한 키의 에코를 본 뒤 다음 키까지 쉬는 시간의 범위(기본 120..220).

.PARAMETER TimeoutMs
  이만큼 지나도 안 바뀌면 그 키는 «놓침»으로 센다(기본 1000 · `KEY_STALE` 과 같다).

.PARAMETER OutCsv
  키마다 한 줄(idx,key,latency_ms,polls,cpu_pct_at)을 쓸 자리. 없으면 안 쓴다.

.PARAMETER UnicodeChar
  `x` 를 KEYEVENTF_UNICODE(VK_PACKET)로 넣는다. 기본은 가상키 `X`(스캔코드 실음) — 사람이 치는
  것과 같은 WM_KEYDOWN+WM_CHAR 길이다. ⚠ 기본은 입력기가 **영문**이어야 한다.

.PARAMETER Label
  요약 줄에 붙일 이름(런 번호·조건).

.EXAMPLE
  # 격리 GUI(pid 1234)에 200 타, 결과를 CSV 로
  powershell -NoProfile -ExecutionPolicy Bypass -File client/scripts/measure_key_latency.ps1 `
    -ProcessId 1234 -Count 200 -OutCsv $env:TEMP\e2_run1.csv -Label run1
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][int]$ProcessId,
  [int]$Count = 200,
  [int]$GapMinMs = 120,
  [int]$GapMaxMs = 220,
  [int]$TimeoutMs = 1000,
  [string]$OutCsv = "",
  [string]$Label = "run",
  # 글자 키(x)를 KEYEVENTF_UNICODE 로 넣는다(기본은 가상키 X — 실제 자판과 같은 길).
  # ⚠ 기본(가상키)은 입력기가 **영문**일 때만 x 가 된다. 한글 조합 모드면 조합 글자가 앱 안에서만
  #   그려져(서버 왕복 없음) 값이 거짓으로 작아진다 — 재기 전에 영문인지 확인한다.
  [switch]$UnicodeChar,
  [int]$SettleMs = 400
)

$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\winlib.ps1"   # 창 찾기·전경 한 벌(Get-AppWindow · Set-AppWindowForeground)

Add-Type -ReferencedAssemblies System.Drawing @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;

public class KeyLat {
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] static extern void SwitchToThisWindow(IntPtr h, bool altTab);
  [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] static extern bool ClientToScreen(IntPtr h, ref POINT p);
  [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr ctx);
  [DllImport("user32.dll")] static extern IntPtr GetDC(IntPtr h);
  [DllImport("user32.dll")] static extern int ReleaseDC(IntPtr h, IntPtr dc);
  [DllImport("gdi32.dll")] static extern IntPtr CreateCompatibleDC(IntPtr dc);
  [DllImport("gdi32.dll")] static extern IntPtr CreateDIBSection(IntPtr dc, ref BITMAPINFO bi, uint usage, out IntPtr bits, IntPtr sec, uint off);
  [DllImport("gdi32.dll")] static extern IntPtr SelectObject(IntPtr dc, IntPtr obj);
  [DllImport("gdi32.dll")] static extern bool DeleteObject(IntPtr obj);
  [DllImport("gdi32.dll")] static extern bool DeleteDC(IntPtr dc);
  [DllImport("gdi32.dll")] static extern bool BitBlt(IntPtr dst, int x, int y, int w, int h, IntPtr src, int sx, int sy, uint rop);
  [DllImport("gdi32.dll")] static extern bool GdiFlush();
  [DllImport("kernel32.dll")] static extern bool GetSystemTimes(out long idle, out long kernel, out long user);
  [DllImport("user32.dll")] static extern uint SendInput(uint n, INPUT[] p, int size);

  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
  [StructLayout(LayoutKind.Sequential)] struct BITMAPINFOHEADER {
    public uint biSize; public int biWidth, biHeight; public ushort biPlanes, biBitCount;
    public uint biCompression, biSizeImage; public int biXPelsPerMeter, biYPelsPerMeter;
    public uint biClrUsed, biClrImportant; }
  [StructLayout(LayoutKind.Sequential)] struct BITMAPINFO { public BITMAPINFOHEADER h; public uint c0; }
  [StructLayout(LayoutKind.Sequential)] struct INPUT { public uint type; public KEYBDINPUT ki; public int pad1, pad2; }
  [StructLayout(LayoutKind.Sequential)] struct KEYBDINPUT { public ushort wVk, wScan; public uint dwFlags, time; public IntPtr extra; }

  const uint SRCCOPY = 0x00CC0020;
  static readonly IntPtr PER_MONITOR_AWARE_V2 = new IntPtr(-4);

  // ── 화면 DC 의 한 직사각형을 떠 두는 그릇 ──
  class Grab : IDisposable {
    public int X, Y, W, H; IntPtr mem, bmp, old, bits; IntPtr screen;
    public Grab(int x, int y, int w, int h) {
      X = x; Y = y; W = w; H = h;
      screen = GetDC(IntPtr.Zero);
      mem = CreateCompatibleDC(screen);
      var bi = new BITMAPINFO();
      bi.h.biSize = (uint)Marshal.SizeOf(typeof(BITMAPINFOHEADER));
      bi.h.biWidth = w; bi.h.biHeight = -h; bi.h.biPlanes = 1; bi.h.biBitCount = 32;
      bmp = CreateDIBSection(mem, ref bi, 0, out bits, IntPtr.Zero, 0);
      old = SelectObject(mem, bmp);
    }
    /// 지금 화면을 떠서 바이트로. 돌려준 배열은 새것이다.
    public byte[] Take() {
      BitBlt(mem, 0, 0, W, H, screen, X, Y, SRCCOPY);
      GdiFlush();
      var b = new byte[W * H * 4];
      Marshal.Copy(bits, b, 0, b.Length);
      return b;
    }
    /// 떠서 `before` 와 다른가만(배열을 안 만든다 — 폴링 한 바퀴를 짧게).
    public bool Differs(byte[] before) {
      BitBlt(mem, 0, 0, W, H, screen, X, Y, SRCCOPY);
      GdiFlush();
      unsafe_compare_buf = unsafe_compare_buf ?? new byte[before.Length];
      Marshal.Copy(bits, unsafe_compare_buf, 0, before.Length);
      for (int i = 0; i < before.Length; i += 4) {
        if (unsafe_compare_buf[i] != before[i] || unsafe_compare_buf[i + 1] != before[i + 1] ||
            unsafe_compare_buf[i + 2] != before[i + 2]) return true;
      }
      return false;
    }
    byte[] unsafe_compare_buf;
    public void Dispose() {
      SelectObject(mem, old); DeleteObject(bmp); DeleteDC(mem); ReleaseDC(IntPtr.Zero, screen);
    }
  }

  /// 두 그림(같은 크기)의 달라진 픽셀 상자. 안 달랐으면 null.
  static int[] DiffBox(byte[] a, byte[] b, int w, int h) {
    int x0 = int.MaxValue, y0 = int.MaxValue, x1 = -1, y1 = -1;
    for (int y = 0; y < h; y++) for (int x = 0; x < w; x++) {
      int i = (y * w + x) * 4;
      if (a[i] != b[i] || a[i + 1] != b[i + 1] || a[i + 2] != b[i + 2]) {
        if (x < x0) x0 = x; if (y < y0) y0 = y; if (x > x1) x1 = x; if (y > y1) y1 = y;
      }
    }
    return x1 < 0 ? null : new int[] { x0, y0, x1, y1 };
  }

  static void Key(ushort vk, char ch) {
    uint flags = (vk == 0) ? 0x0004u /*UNICODE*/ : 0u;
    var down = new INPUT { type = 1, ki = new KEYBDINPUT { wVk = vk, wScan = (ushort)ch, dwFlags = flags } };
    var up = down; up.ki.dwFlags = flags | 0x0002u /*KEYUP*/;
    SendInput(2, new[] { down, up }, Marshal.SizeOf(typeof(INPUT)));
  }
  /// 글자 키를 어떻게 넣나 — true 면 가상키 `X`(스캔코드 실음 · 실제 자판과 같은 WM_KEYDOWN+WM_CHAR),
  /// false 면 KEYEVENTF_UNICODE(VK_PACKET · IME 를 우회).
  public static bool VkChar = true;
  [DllImport("user32.dll")] static extern uint MapVirtualKey(uint code, uint type);
  static void KeyVk(ushort vk) {
    ushort scan = (ushort)MapVirtualKey(vk, 0);
    var down = new INPUT { type = 1, ki = new KEYBDINPUT { wVk = vk, wScan = scan, dwFlags = 0 } };
    var up = down; up.ki.dwFlags = 0x0002u;
    SendInput(2, new[] { down, up }, Marshal.SizeOf(typeof(INPUT)));
  }
  static void Type(int i) {
    if (i % 2 == 1) { KeyVk(0x08 /*VK_BACK*/); return; }
    if (VkChar) KeyVk(0x58 /*'X' → 'x'*/); else Key(0, 'x');
  }

  // ── CPU 부하 표본(1초마다) ──
  static long pIdle, pKern, pUser;
  public static double CpuNow() {
    long i, k, u; GetSystemTimes(out i, out k, out u);
    long di = i - pIdle, dk = k - pKern, du = u - pUser;
    pIdle = i; pKern = k; pUser = u;
    long tot = dk + du;               // kernel 에 idle 이 들어 있다
    return tot <= 0 ? 0 : 100.0 * (tot - di) / tot;
  }

  public class Result {
    public List<double> Ms = new List<double>();
    public List<int> Idx = new List<int>();     // 몇 번째 타였나(짝수 = x · 홀수 = BS)
    public List<int> Polls = new List<int>();
    public List<double> PollMs = new List<double>();
    public List<double> CpuAt = new List<double>();
    public List<double> Cpu = new List<double>();
    public int Misses;
    public int Disturbed;   // 재는 동안 전경을 잃어 버린 표본(남의 창이 위에 떴을 수 있다)
    public int Steals;      // 전경을 빼앗긴 횟수
    public string Region;
    public string Error;
  }

  /// 전경을 되찾는다. ⛔ ALT 를 누르는 길(`winlib` 의 Raise ⑴)은 쓰지 않는다 — pytmux-gui 는 ALT 한 번에
  /// 메뉴줄을 열고, 그러면 다음 키가 패널이 아니라 메뉴로 간다(실측 2026-12-10).
  static bool Regain(IntPtr hwnd, int waitMs) {
    var until = DateTime.UtcNow.AddMilliseconds(waitMs);
    while (DateTime.UtcNow < until) {
      Thread.Sleep(300);                                   // 훔친 창(테스트가 띄운 콘솔 등)이 지나가게
      if (GetForegroundWindow() == hwnd) return true;
      SetForegroundWindow(hwnd);
      if (GetForegroundWindow() != hwnd) SwitchToThisWindow(hwnd, true);
      Thread.Sleep(200);
      if (GetForegroundWindow() == hwnd) return true;
    }
    return false;
  }

  /// 몇 번까지 전경을 되찾나 — 넘으면 «이 상자에서는 지금 못 잰다»로 멈춘다.
  public static int MaxSteals = 40;

  public static Result Run(IntPtr hwnd, int count, int gapMin, int gapMax, int timeoutMs, int settleMs) {
    var res = new Result();
    IntPtr prevCtx = SetThreadDpiAwarenessContext(PER_MONITOR_AWARE_V2);
    try {
      RECT cr; GetClientRect(hwnd, out cr);
      POINT o = new POINT(); ClientToScreen(hwnd, ref o);
      int cw = cr.Right - cr.Left, ch = cr.Bottom - cr.Top;
      if (cw < 64 || ch < 64) { res.Error = "클라 영역이 이상하다: " + cw + "x" + ch; return res; }

      // ── 보정: 무엇이 바뀌나 ──
      Func<bool> fg = () => GetForegroundWindow() == hwnd;
      if (!fg()) { res.Error = "대상 창이 앞에 없다 — 남의 창에 키를 넣지 않는다."; return res; }
      int[] box;
      using (var full = new Grab(o.X, o.Y, cw, ch)) {
        // 입력 없이도 움직이나 — 남의 창이 잠깐 위에 떠도 «움직인다»로 보이므로 몇 번 다시 본다.
        byte[] a = null;
        for (int tries = 0; ; tries++) {
          if (!fg() && !Regain(hwnd, 10000)) { res.Error = "보정 전에 전경을 못 되찾았다."; return res; }
          a = full.Take();
          Thread.Sleep(settleMs);
          var a2 = full.Take();
          if (DiffBox(a, a2, cw, ch) == null && fg()) break;
          if (tries >= 4) { res.Error = "입력 없이도 화면이 움직인다(깜빡임·시계·출력·남의 창?) — 유휴가 아니다."; return res; }
        }
        if (!fg()) { res.Error = "보정 중 전경을 잃었다."; return res; }
        Type(0); Thread.Sleep(settleMs);
        var b = full.Take();
        if (!fg()) { res.Error = "보정 중 전경을 잃었다."; return res; }
        Type(1); Thread.Sleep(settleMs);
        var c = full.Take();
        var d1 = DiffBox(a, b, cw, ch);
        var d2 = DiffBox(b, c, cw, ch);
        if (d1 == null || d2 == null) { res.Error = "보정 키에 화면이 안 바뀌었다(키가 안 들어갔거나 셸이 에코를 안 한다)."; return res; }
        if (DiffBox(a, c, cw, ch) != null) { res.Error = "x 다음 BS 로 원상 복귀가 안 됐다 — 셸이 유휴 프롬프트가 아니다."; return res; }
        box = new int[] { Math.Min(d1[0], d2[0]), Math.Min(d1[1], d2[1]), Math.Max(d1[2], d2[2]), Math.Max(d1[3], d2[3]) };
      }
      int pad = 4;
      int bx = Math.Max(0, box[0] - pad), by = Math.Max(0, box[1] - pad);
      int bw = Math.Min(cw, box[2] + pad + 1) - bx, bh = Math.Min(ch, box[3] + pad + 1) - by;
      if ((long)bw * bh > (long)cw * ch / 5) { res.Error = "바뀐 자리가 너무 넓다(" + bw + "x" + bh + ") — 한 칸 에코가 아니다."; return res; }
      res.Region = string.Format("client+({0},{1}) {2}x{3} px(물리) · 클라 {4}x{5}", bx, by, bw, bh, cw, ch);

      // ── CPU 표본 실 ──
      bool stop = false;
      CpuNow();
      var cpuThread = new Thread(() => { while (!stop) { Thread.Sleep(1000); lock (res.Cpu) res.Cpu.Add(CpuNow()); } });
      cpuThread.IsBackground = true; cpuThread.Start();

      var rng = new Random();
      var sw = Stopwatch.StartNew();
      using (var g = new Grab(o.X + bx, o.Y + by, bw, bh)) {
        for (int i = 0; i < count; i++) {
          // ★ 전경은 **키마다** 본다. 같은 상자에서 다른 일이 콘솔 창을 띄우면 전경이 잠깐 넘어간다
          //   (실측 2026-12-10: 병렬 테스트 스위트의 pythonw 서버 콘솔이 몇 초마다). 그 사이에는
          //   키를 안 넣고, 지나가면 되찾아 같은 타를 다시 친다. 되찾기를 MaxSteals 번 넘게 하면 멈춘다.
          if (!fg()) {
            res.Steals++;
            if (res.Steals > MaxSteals || !Regain(hwnd, 10000)) {
              res.Error = "측정 " + i + " 번째에서 전경을 잃고 못 되찾았다(빼앗김 " + res.Steals + "회) — 멈춘다(남의 창에 키를 넣지 않는다).";
              break;
            }
            Thread.Sleep(settleMs);
            i--; continue;
          }
          var before = g.Take();
          // ⛔ 위의 BitBlt 가 합성 한 박자(~17ms)를 기다린다 — 그 사이에 전경이 넘어갈 수 있으니
          //   **치기 바로 앞에서** 다시 본다(이 확인이 없을 때 실측으로 키 하나가 남의 창 쪽으로 샜을 수
          //   있었다: 놓침 2 = x 하나 + 뒤따른 빈 줄 BS).
          if (!fg()) { i--; continue; }
          int polls = 0;
          double t0 = sw.Elapsed.TotalMilliseconds;
          Type(i);
          double hit = -1;
          while (true) {
            polls++;
            bool diff = g.Differs(before);
            double t = sw.Elapsed.TotalMilliseconds;
            if (diff) { hit = t - t0; break; }
            if (t - t0 > timeoutMs) break;
          }
          // 재는 동안 전경이 넘어갔으면 그 픽셀 변화가 남의 창일 수 있다 — 표본으로 안 센다.
          if (!fg()) { res.Disturbed++; Thread.Sleep(rng.Next(gapMin, gapMax + 1)); continue; }
          double last; lock (res.Cpu) last = res.Cpu.Count > 0 ? res.Cpu[res.Cpu.Count - 1] : -1;
          if (hit < 0) { res.Misses++; }
          else { res.Ms.Add(hit); res.Idx.Add(i); res.Polls.Add(polls); res.PollMs.Add(hit / polls); res.CpuAt.Add(last); }
          Thread.Sleep(rng.Next(gapMin, gapMax + 1));
        }
      }
      stop = true; cpuThread.Join(1500);
      // 홀수 타로 끝났으면 x 하나가 남는다 — 지운다(프롬프트를 원상으로).
      if (count % 2 == 1 && fg()) Type(1);
      return res;
    } finally {
      SetThreadDpiAwarenessContext(prevCtx);
    }
  }
}
'@

function Get-Quantile([double[]]$sorted, [double]$q) {
  if ($sorted.Count -eq 0) { return [double]::NaN }
  $idx = [math]::Min([math]::Max([int][math]::Ceiling($sorted.Count * $q), 1), $sorted.Count) - 1
  return $sorted[$idx]
}

$hwnd = Get-AppWindow -ProcessId $ProcessId -TimeoutSec 10
if (-not (Set-AppWindowForeground -Hwnd $hwnd -SettleMs 250)) {
  throw "대상 창을 앞으로 못 올렸다 — 남의 창에 키를 넣지 않는다."
}
Start-Sleep -Milliseconds $SettleMs

[KeyLat]::VkChar = -not $UnicodeChar
$r = [KeyLat]::Run($hwnd, $Count, $GapMinMs, $GapMaxMs, $TimeoutMs, $SettleMs)
if ($r.Region) { Write-Output "[$Label] 폴링 자리: $($r.Region)" }
if ($r.Error) { Write-Warning "[$Label] $($r.Error)" }

$ms = [double[]]($r.Ms | Sort-Object)
if ($OutCsv) {
  $lines = @('idx,key,latency_ms,polls,cpu_pct_last_1s')
  for ($i = 0; $i -lt $r.Ms.Count; $i++) {
    $k = $r.Idx[$i]
    $lines += ('{0},{1},{2:F3},{3},{4:F1}' -f $k, $(if ($k % 2 -eq 0) { 'x' } else { 'BS' }), $r.Ms[$i], $r.Polls[$i], $r.CpuAt[$i])
  }
  $lines | Set-Content -Encoding utf8 -Path $OutCsv
}
if ($ms.Count -eq 0) { throw "[$Label] 표본이 없다." }

$pollSorted = [double[]]($r.PollMs | Sort-Object)
$cpu = [double[]]$r.Cpu
$cpuAvg = if ($cpu.Count) { ($cpu | Measure-Object -Average).Average } else { [double]::NaN }
$cpuMax = if ($cpu.Count) { ($cpu | Measure-Object -Maximum).Maximum } else { [double]::NaN }
$mean = ($ms | Measure-Object -Average).Average
'[{0}] n={1} 놓침={2} 버림={12} 빼앗김={13} · p50 {3:F1} · p95 {4:F1} · p99 {5:F1} · max {6:F1} · 평균 {7:F1} ms · 폴링 한 바퀴 중앙 {8:F2} ms · CPU 평균 {9:F0}% 최대 {10:F0}% ({11} 표본)' -f `
  $Label, $ms.Count, $r.Misses, (Get-Quantile $ms 0.5), (Get-Quantile $ms 0.95), (Get-Quantile $ms 0.99),
  $ms[-1], $mean, (Get-Quantile $pollSorted 0.5), $cpuAvg, $cpuMax, $cpu.Count, $r.Disturbed, $r.Steals
# 키 종류별(글자 x · BS) — `-UnicodeChar` 면 둘은 GUI 안에서 **다른 길**을 탄다(글자 = TypedCharacters →
# handle_typed · BS = 키 누름 → handle_key). 섞인 분위만 보면 한쪽의 박자 대기가 가려진다(pytmux-924 가 그 자리다).
foreach ($kind in @(@{ n = 'x'; m = 0 }, @{ n = 'BS'; m = 1 })) {
  $sub = @(); for ($i = 0; $i -lt $r.Ms.Count; $i++) { if ($r.Idx[$i] % 2 -eq $kind.m) { $sub += $r.Ms[$i] } }
  $sub = [double[]]($sub | Sort-Object)
  if ($sub.Count) {
    '[{0}]   {1,-2} n={2} · p50 {3:F1} · p95 {4:F1} · p99 {5:F1} ms' -f $Label, $kind.n, $sub.Count,
      (Get-Quantile $sub 0.5), (Get-Quantile $sub 0.95), (Get-Quantile $sub 0.99)
  }
}
if ($r.Error) { exit 2 }
