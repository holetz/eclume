//! The clip as the server receives it: WAV, 16 kHz, mono, 16-bit. At 32 kB/s a 300 s clip is 9.6 MB,
//! under the 10 MiB ceiling of `POST /dictation/transcriptions`, and needs no encoder state.

/// The rate the clip is sent at.
pub const RATE: u32 = 16_000;

/// Resamples by linear interpolation: speech for transcription needs no more.
pub fn resample(samples: &[f32], from: u32, to: u32) -> Vec<f32> {
    if from == to || samples.is_empty() || from == 0 {
        return samples.to_vec();
    }
    let ratio = f64::from(from) / f64::from(to);
    let len = (samples.len() as f64 / ratio).floor() as usize;
    (0..len)
        .map(|i| {
            let position = i as f64 * ratio;
            let index = position as usize;
            let fraction = (position - index as f64) as f32;
            let a = samples[index];
            let b = samples.get(index + 1).copied().unwrap_or(a);
            a + (b - a) * fraction
        })
        .collect()
}

/// A RIFF/WAVE file of `samples` (mono, [`RATE`] Hz, signed 16-bit little-endian).
pub fn encode(samples: &[f32]) -> Vec<u8> {
    let data_len = (samples.len() * 2) as u32;
    let mut out = Vec::with_capacity(44 + samples.len() * 2);
    out.extend_from_slice(b"RIFF");
    out.extend_from_slice(&(36 + data_len).to_le_bytes());
    out.extend_from_slice(b"WAVEfmt ");
    out.extend_from_slice(&16u32.to_le_bytes());
    out.extend_from_slice(&1u16.to_le_bytes()); // PCM
    out.extend_from_slice(&1u16.to_le_bytes()); // mono
    out.extend_from_slice(&RATE.to_le_bytes());
    out.extend_from_slice(&(RATE * 2).to_le_bytes());
    out.extend_from_slice(&2u16.to_le_bytes());
    out.extend_from_slice(&16u16.to_le_bytes());
    out.extend_from_slice(b"data");
    out.extend_from_slice(&data_len.to_le_bytes());
    for sample in samples {
        let value = (sample.clamp(-1.0, 1.0) * f32::from(i16::MAX)).round() as i16;
        out.extend_from_slice(&value.to_le_bytes());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn header_describes_16k_mono_pcm() {
        let wav = encode(&[0.0, 0.5, -0.5, 1.5]);
        assert_eq!(&wav[0..4], b"RIFF");
        assert_eq!(&wav[8..12], b"WAVE");
        assert_eq!(u32::from_le_bytes(wav[24..28].try_into().unwrap()), RATE);
        assert_eq!(u16::from_le_bytes(wav[22..24].try_into().unwrap()), 1);
        assert_eq!(u32::from_le_bytes(wav[40..44].try_into().unwrap()), 8);
        assert_eq!(wav.len(), 44 + 8);
        let sample = |i: usize| i16::from_le_bytes(wav[44 + 2 * i..46 + 2 * i].try_into().unwrap());
        assert_eq!(sample(0), 0);
        assert_eq!(sample(1), 16384);
        assert_eq!(sample(2), -16384);
        // Clipped, never wrapped.
        assert_eq!(sample(3), i16::MAX);
    }

    #[test]
    fn resampling_keeps_the_duration() {
        let one_second: Vec<f32> = (0..48_000).map(|i| (i as f32 / 100.0).sin()).collect();
        let down = resample(&one_second, 48_000, RATE);
        assert_eq!(down.len(), 16_000);
        let same = resample(&one_second, 48_000, 48_000);
        assert_eq!(same.len(), one_second.len());
        let up = resample(&[0.0, 1.0], 8_000, 16_000);
        assert_eq!(up.len(), 4);
        assert!((up[1] - 0.5).abs() < 1e-6);
        assert!(resample(&[], 44_100, RATE).is_empty());
    }
}
