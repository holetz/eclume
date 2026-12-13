//! Push-to-talk dictation, independent of Tauri so it is tested without a window: a short clip is
//! captured from a source ([`clip`]), encoded as 16 kHz mono WAV ([`wav`]), turned into text by a
//! [`flow::Transcriber`] and delivered with a [`paste::PasteKey`] by a [`flow::Delivery`], and the
//! last dictations are kept locally ([`history`]). The sound cues are synthesised in [`cue`].

pub mod clip;
pub mod cue;
pub mod flow;
pub mod history;
pub mod kept;
pub mod paste;
pub mod wav;
