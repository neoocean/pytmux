//! pytmux 서버의 화면 쪽 — VT 파서·화면 모델·스크롤백·그래픽.
//!
//! 정본은 파이썬(`pytmuxlib/vtparse.py`·`nativescreen.py`·`model.py` 의 `Pane`)이다.
//! 이 크레이트는 UI 도 소켓도 모른다: 바이트를 먹고, 격자와 와이어 행을 낸다.
//! 대조는 정본이 뽑은 픽스처(`tests/fixtures/`)로 한다.

pub mod width;
pub mod parser;
pub mod screen;
pub mod scrollback;
pub mod wire;
pub mod pane;
pub mod gfx;
