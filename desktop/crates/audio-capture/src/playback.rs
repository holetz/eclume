//! Plays a short mono sound on the default output device, via `cpal` (the dictation cues).
//!
//! It blocks until the sound ends, so the caller runs it on a thread of its own and the capture
//! never waits for audio output.

use std::sync::mpsc;
use std::time::Duration;

use anyhow::{Context, Result, anyhow};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{FromSample, SizedSample};

/// How long past the sound's own length playback waits for the device before giving up.
const SLACK: Duration = Duration::from_millis(1500);

/// Opens the default output device, asks `synth` for the samples at the device's sample rate and
/// plays them, mono copied to every channel. Returns when the sound ended.
pub fn play_mono(synth: impl FnOnce(u32) -> Vec<f32>) -> Result<()> {
    let host = cpal::default_host();
    let device = host
        .default_output_device()
        .ok_or_else(|| anyhow!("no output device"))?;
    let config = device
        .default_output_config()
        .context("the output device gave no default configuration")?;
    let rate = config.sample_rate();
    let samples = synth(rate);
    let length = Duration::from_secs_f64(samples.len() as f64 / f64::from(rate));
    let stream_config = config.config();
    let channels = usize::from(config.channels());
    let (done_tx, done_rx) = mpsc::channel::<()>();

    let stream = match config.sample_format() {
        cpal::SampleFormat::I16 => {
            build::<i16>(&device, &stream_config, channels, samples, done_tx)
        }
        cpal::SampleFormat::I32 => {
            build::<i32>(&device, &stream_config, channels, samples, done_tx)
        }
        cpal::SampleFormat::U16 => {
            build::<u16>(&device, &stream_config, channels, samples, done_tx)
        }
        cpal::SampleFormat::F32 => {
            build::<f32>(&device, &stream_config, channels, samples, done_tx)
        }
        cpal::SampleFormat::F64 => {
            build::<f64>(&device, &stream_config, channels, samples, done_tx)
        }
        other => return Err(anyhow!("unsupported output sample format: {other:?}")),
    }
    .context("could not build the output stream")?;

    stream.play().context("could not start the output stream")?;
    // The callback signals when the last sample was handed over; a little more lets the device
    // play what it buffered.
    if done_rx.recv_timeout(length + SLACK).is_ok() {
        std::thread::sleep(Duration::from_millis(60));
    }
    drop(stream);
    Ok(())
}

fn build<S>(
    device: &cpal::Device,
    config: &cpal::StreamConfig,
    channels: usize,
    samples: Vec<f32>,
    done: mpsc::Sender<()>,
) -> Result<cpal::Stream, cpal::BuildStreamError>
where
    S: SizedSample + FromSample<f32>,
{
    let mut position = 0_usize;
    device.build_output_stream::<S, _, _>(
        config,
        move |data: &mut [S], _info: &cpal::OutputCallbackInfo| {
            for frame in data.chunks_mut(channels.max(1)) {
                let value = samples.get(position).copied().unwrap_or(0.0);
                position += 1;
                for slot in frame {
                    *slot = S::from_sample_(value);
                }
            }
            if position >= samples.len() {
                let _ = done.send(());
            }
        },
        move |err| log::warn!("cue output stream error: {err}"),
        None,
    )
}
