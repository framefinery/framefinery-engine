use std::cell::RefCell;

use framefinery::{encoder, Frame, FrameInfo, PixelFormat, VideoEncodeOutput, VideoEncoderSession};

const STATUS_OK: i32 = 0;
const STATUS_ERROR: i32 = -1;
const CODEC_AV2: u32 = 1;
const CODEC_VVC: u32 = 2;
const VERSION: &str = env!("CARGO_PKG_VERSION");

thread_local! {
    static STATE: RefCell<WasmState> = RefCell::new(WasmState::default());
    static LAST_ERROR: RefCell<Vec<u8>> = RefCell::new(Vec::new());
}

#[derive(Default)]
struct WasmState {
    session: Option<Box<dyn VideoEncoderSession>>,
    finalized: bool,
    input_rgba: Vec<u8>,
    pending_output: Vec<u8>,
    stats: EncodeStats,
}

#[derive(Clone, Copy)]
enum WasmCodec {
    Av2,
    Vvc,
}

#[derive(Clone, Copy)]
struct EncodeStats {
    frames: usize,
    total_bytes: usize,
    psnr_count: usize,
    psnr_all: f64,
}

impl Default for EncodeStats {
    fn default() -> Self {
        Self {
            frames: 0,
            total_bytes: 0,
            psnr_count: 0,
            psnr_all: f64::NAN,
        }
    }
}

impl WasmCodec {
    fn parse(value: u32) -> WasmResult<Self> {
        match value {
            CODEC_AV2 => Ok(Self::Av2),
            CODEC_VVC => Ok(Self::Vvc),
            _ => Err(format!(
                "unsupported codec id {value}; expected {CODEC_AV2} for av2 or {CODEC_VVC} for vvc"
            )),
        }
    }

    fn as_str(self) -> &'static str {
        match self {
            Self::Av2 => "av2",
            Self::Vvc => "vvc",
        }
    }
}

type WasmResult<T> = std::result::Result<T, String>;

#[no_mangle]
pub extern "C" fn ff_wasm_codec_av2() -> u32 {
    CODEC_AV2
}

#[no_mangle]
pub extern "C" fn ff_wasm_codec_vvc() -> u32 {
    CODEC_VVC
}

#[no_mangle]
pub extern "C" fn ff_wasm_version_ptr() -> u32 {
    VERSION.as_ptr() as u32
}

#[no_mangle]
pub extern "C" fn ff_wasm_version_len() -> u32 {
    VERSION.len() as u32
}

#[no_mangle]
pub extern "C" fn ff_wasm_configure(
    codec: u32,
    width: u32,
    height: u32,
    max_frames: u32,
    lossless: u32,
    qp: u32,
    gop: i32,
) -> i32 {
    run_status(|| configure(codec, width, height, max_frames, lossless != 0, qp, gop))
}

#[no_mangle]
pub extern "C" fn ff_wasm_input_ptr() -> u32 {
    STATE.with(|state| {
        let mut state = state.borrow_mut();
        if state.input_rgba.is_empty() {
            0
        } else {
            state.input_rgba.as_mut_ptr() as u32
        }
    })
}

#[no_mangle]
pub extern "C" fn ff_wasm_input_len() -> u32 {
    STATE.with(|state| saturating_u32(state.borrow().input_rgba.len()))
}

#[no_mangle]
pub extern "C" fn ff_wasm_encode_frame() -> i32 {
    run_status(encode_frame_from_rgba)
}

#[no_mangle]
pub extern "C" fn ff_wasm_flush() -> i32 {
    run_status(flush)
}

#[no_mangle]
pub extern "C" fn ff_wasm_abort() {
    STATE.with(|state| *state.borrow_mut() = WasmState::default());
    clear_error();
}

#[no_mangle]
pub extern "C" fn ff_wasm_output_ptr() -> u32 {
    STATE.with(|state| {
        let state = state.borrow();
        if state.pending_output.is_empty() {
            0
        } else {
            state.pending_output.as_ptr() as u32
        }
    })
}

#[no_mangle]
pub extern "C" fn ff_wasm_output_len() -> u32 {
    STATE.with(|state| saturating_u32(state.borrow().pending_output.len()))
}

#[no_mangle]
pub extern "C" fn ff_wasm_drain_output() {
    STATE.with(|state| state.borrow_mut().pending_output.clear());
}

#[no_mangle]
pub extern "C" fn ff_wasm_encoded_frames() -> u32 {
    STATE.with(|state| saturating_u32(state.borrow().stats.frames))
}

#[no_mangle]
pub extern "C" fn ff_wasm_encoded_bytes() -> u32 {
    STATE.with(|state| saturating_u32(state.borrow().stats.total_bytes))
}

#[no_mangle]
pub extern "C" fn ff_wasm_psnr_all() -> f64 {
    STATE.with(|state| state.borrow().stats.psnr_all)
}

#[no_mangle]
pub extern "C" fn ff_wasm_last_error_ptr() -> u32 {
    LAST_ERROR.with(|error| {
        let error = error.borrow();
        if error.is_empty() {
            0
        } else {
            error.as_ptr() as u32
        }
    })
}

#[no_mangle]
pub extern "C" fn ff_wasm_last_error_len() -> u32 {
    LAST_ERROR.with(|error| saturating_u32(error.borrow().len()))
}

fn configure(
    codec: u32,
    width: u32,
    height: u32,
    max_frames: u32,
    lossless: bool,
    qp: u32,
    gop: i32,
) -> WasmResult<()> {
    let codec = WasmCodec::parse(codec)?;
    let width = usize::try_from(width).map_err(|_| "width does not fit usize".to_string())?;
    let height = usize::try_from(height).map_err(|_| "height does not fit usize".to_string())?;
    let max_frames =
        usize::try_from(max_frames).map_err(|_| "frame count does not fit usize".to_string())?;
    if max_frames == 0 {
        return Err("max_frames must be greater than zero".to_string());
    }
    let qp = u8::try_from(qp).map_err(|_| "qp must be in the range 1..255".to_string())?;
    let info = FrameInfo::new(width, height, PixelFormat::Gbrp8).map_err(|err| err.to_string())?;
    let rgba_frame_len = checked_frame_len(width, height, 4)?;

    let builder = encoder(codec.as_str())
        .map_err(|err| err.to_string())?
        .input(info)
        .frame_limit(max_frames)
        .metrics_only()
        .gop(gop)
        .map_err(|err| err.to_string())?;
    let builder = if lossless {
        builder.lossless()
    } else {
        builder.qp(qp).map_err(|err| err.to_string())?
    };
    STATE.with(|state| {
        let mut state = state.borrow_mut();
        state.require_drained()?;
        let session = builder.build().map_err(|err| err.to_string())?;
        *state = WasmState {
            session: Some(session),
            input_rgba: vec![0; rgba_frame_len],
            ..WasmState::default()
        };
        Ok(())
    })
}

fn encode_frame_from_rgba() -> WasmResult<()> {
    STATE.with(|state| {
        let mut state = state.borrow_mut();
        state.require_drained()?;
        if state.finalized {
            return Err("WASM encoder is finalized".to_string());
        }
        let WasmState {
            session,
            input_rgba,
            ..
        } = &mut *state;
        let session = session
            .as_mut()
            .ok_or_else(|| "WASM encoder is not configured".to_string())?;
        let info = session.config().input;
        let mut gbrp = vec![0; info.expected_len()];
        rgba_to_gbrp8(input_rgba, &mut gbrp, info.width * info.height);
        let frame = Frame::new(info, gbrp).map_err(|err| err.to_string())?;
        let output = session.encode_frame(frame).map_err(|err| err.to_string())?;
        state.stats.frames += 1;
        append_encode_output(&mut state, output);
        Ok(())
    })
}

fn flush() -> WasmResult<()> {
    STATE.with(|state| {
        let mut state = state.borrow_mut();
        state.require_drained()?;
        if state.finalized {
            return Ok(());
        }
        let session = state
            .session
            .as_mut()
            .ok_or_else(|| "WASM encoder is not configured".to_string())?;
        let output = session.flush().map_err(|err| err.to_string())?;
        append_encode_output(&mut state, output);
        state.session = None;
        state.input_rgba = Vec::new();
        state.finalized = true;
        Ok(())
    })
}

impl WasmState {
    fn require_drained(&self) -> WasmResult<()> {
        if self.pending_output.is_empty() {
            Ok(())
        } else {
            Err("drain pending WASM encoder output first".to_string())
        }
    }
}

fn append_encode_output(state: &mut WasmState, frame_output: VideoEncodeOutput) {
    for chunk in frame_output.chunks {
        state.pending_output.extend_from_slice(&chunk.data);
    }
    state.stats.total_bytes = state
        .stats
        .total_bytes
        .saturating_add(state.pending_output.len());
    for metric in frame_output.metrics {
        if let Some(psnr) = metric.psnr {
            let previous_sum = if state.stats.psnr_count == 0 {
                0.0
            } else {
                state.stats.psnr_all * state.stats.psnr_count as f64
            };
            state.stats.psnr_count += 1;
            state.stats.psnr_all = (previous_sum + psnr) / state.stats.psnr_count as f64;
        }
    }
}

fn rgba_to_gbrp8(input: &[u8], output: &mut [u8], pixels: usize) {
    let (g_plane, rest) = output.split_at_mut(pixels);
    let (b_plane, r_plane) = rest.split_at_mut(pixels);
    for pixel in 0..pixels {
        let base = pixel * 4;
        r_plane[pixel] = input[base];
        g_plane[pixel] = input[base + 1];
        b_plane[pixel] = input[base + 2];
    }
}

fn checked_frame_len(width: usize, height: usize, channels: usize) -> WasmResult<usize> {
    width
        .checked_mul(height)
        .and_then(|pixels| pixels.checked_mul(channels))
        .ok_or_else(|| "frame byte length overflow".to_string())
}

fn run_status(action: impl FnOnce() -> WasmResult<()>) -> i32 {
    match action() {
        Ok(()) => {
            clear_error();
            STATUS_OK
        }
        Err(err) => {
            set_error(err);
            STATUS_ERROR
        }
    }
}

fn set_error(error: String) {
    LAST_ERROR.with(|last_error| {
        *last_error.borrow_mut() = error.into_bytes();
    });
}

fn clear_error() {
    LAST_ERROR.with(|last_error| last_error.borrow_mut().clear());
}

fn saturating_u32(value: usize) -> u32 {
    u32::try_from(value).unwrap_or(u32::MAX)
}
