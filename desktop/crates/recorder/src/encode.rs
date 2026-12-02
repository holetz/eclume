//! Encodes the mixed stream as mono 16 kHz Ogg/Opus (RFC 7845).
//!
//! The `OpusHead` and `OpusTags` headers each occupy one page. Audio packets (20 ms frames) are
//! grouped into ~1 s pages, and each page is flushed to the writer: if the process dies midway,
//! what was already written remains readable. The granule position uses 48 kHz units, as the
//! format requires, and the last page's position marks the exact duration.

use std::io::{Read, Seek, Write};

use anyhow::{bail, Context, Result};
use ogg::writing::{PacketWriteEndInfo, PacketWriter};
use ogg::PacketReader;
use opus::{Application, Bitrate, Channels, Encoder};

use crate::mix::{FRAME, TARGET_RATE};

/// Default bitrate: 24 kbps, in the Opus speech range.
pub const DEFAULT_BITRATE: i32 = 24_000;
/// Packets per page: 50 frames of 20 ms = 1 s.
const PACKETS_PER_PAGE: u32 = 50;
/// The Ogg/Opus granule counts samples at 48 kHz.
const GRANULE_PER_SAMPLE: u64 = (48_000 / TARGET_RATE) as u64;
/// Granule units per millisecond of audio.
const GRANULE_PER_MS: u64 = 48;
/// Granule units per 20 ms packet.
const GRANULE_PER_FRAME: u64 = FRAME as u64 * GRANULE_PER_SAMPLE;
const MAX_PACKET: usize = 4_000;
const VENDOR: &str = concat!("eclume-desktop ", env!("CARGO_PKG_VERSION"));

/// Mono 16 kHz Ogg/Opus writer over any `Write`.
pub struct OggOpusWriter<W: Write> {
    encoder: Encoder,
    packets: PacketWriter<'static, W>,
    serial: u32,
    /// Encoder lookahead, at 16 kHz.
    lookahead: usize,
    pending: Vec<f32>,
    /// Real samples received (16 kHz), excluding final padding.
    samples_in: u64,
    /// Samples already encoded (16 kHz), including padding.
    samples_encoded: u64,
    packets_in_page: u32,
    /// The last packet is held so it can carry the end-of-stream flag.
    held: Option<Vec<u8>>,
}

impl<W: Write> OggOpusWriter<W> {
    /// Writes the headers and prepares the encoder.
    pub fn new(writer: W, bitrate: i32, serial: u32) -> Result<Self> {
        let mut encoder = Encoder::new(TARGET_RATE, Channels::Mono, Application::Voip)
            .context("falha ao criar o encoder Opus")?;
        encoder
            .set_bitrate(Bitrate::Bits(bitrate))
            .context("falha ao ajustar a taxa de bits do Opus")?;
        let lookahead = usize::try_from(
            encoder
                .get_lookahead()
                .context("falha ao ler o lookahead do Opus")?,
        )
        .unwrap_or(0);

        let mut packets = PacketWriter::new(writer);
        let pre_skip = u16::try_from(lookahead as u64 * GRANULE_PER_SAMPLE)
            .context("pre-skip fora da faixa")?;
        packets
            .write_packet(opus_head(pre_skip), serial, PacketWriteEndInfo::EndPage, 0)
            .context("falha ao escrever o OpusHead")?;
        packets
            .write_packet(opus_tags(), serial, PacketWriteEndInfo::EndPage, 0)
            .context("falha ao escrever o OpusTags")?;
        packets.inner_mut().flush()?;

        Ok(Self {
            encoder,
            packets,
            serial,
            lookahead,
            pending: Vec::with_capacity(FRAME * 2),
            samples_in: 0,
            samples_encoded: 0,
            packets_in_page: 0,
            held: None,
        })
    }

    fn pre_skip(&self) -> u64 {
        self.lookahead as u64 * GRANULE_PER_SAMPLE
    }

    /// Real samples received so far (16 kHz).
    pub fn samples(&self) -> u64 {
        self.samples_in
    }

    /// Encodes mono 16 kHz samples; incomplete frames wait for the next call.
    pub fn write(&mut self, samples: &[f32]) -> Result<()> {
        self.samples_in += samples.len() as u64;
        self.pending.extend_from_slice(samples);
        let full = self.pending.len() / FRAME * FRAME;
        let frames: Vec<f32> = self.pending.drain(..full).collect();
        for frame in frames.as_chunks::<FRAME>().0 {
            self.encode_frame(frame)?;
        }
        Ok(())
    }

    fn encode_frame(&mut self, frame: &[f32]) -> Result<()> {
        let packet = self
            .encoder
            .encode_vec_float(frame, MAX_PACKET)
            .context("falha ao codificar um frame Opus")?;
        self.samples_encoded += FRAME as u64;
        if let Some(previous) = self.held.replace(packet) {
            self.emit(previous, false)?;
        }
        Ok(())
    }

    /// Writes a packet. The granule is the total decodable up to its end, at 48 kHz and
    /// including pre-skip; for the last packet, it is pre-skip plus real samples, trimming the
    /// padding.
    fn emit(&mut self, packet: Vec<u8>, last: bool) -> Result<()> {
        let granule = if last {
            self.pre_skip() + self.samples_in * GRANULE_PER_SAMPLE
        } else {
            // The held packet is the newest; this one ends one frame before it.
            (self.samples_encoded - FRAME as u64) * GRANULE_PER_SAMPLE
        };
        self.packets_in_page += 1;
        let end = if last {
            PacketWriteEndInfo::EndStream
        } else if self.packets_in_page >= PACKETS_PER_PAGE {
            PacketWriteEndInfo::EndPage
        } else {
            PacketWriteEndInfo::NormalPacket
        };
        let page_closed = end != PacketWriteEndInfo::NormalPacket;
        self.packets
            .write_packet(packet, self.serial, end, granule)
            .context("falha ao escrever um pacote Ogg")?;
        if page_closed {
            self.packets_in_page = 0;
            self.packets.inner_mut().flush()?;
        }
        Ok(())
    }

    /// Encodes the remainder (including lookahead), closes the stream and returns the writer.
    pub fn finish(mut self) -> Result<W> {
        // Silence to push out the lookahead and complete the last frame.
        let tail = self.lookahead + (FRAME - (self.pending.len() + self.lookahead) % FRAME) % FRAME;
        self.pending.extend(std::iter::repeat_n(0.0, tail));
        let frames: Vec<f32> = std::mem::take(&mut self.pending);
        for frame in frames.as_chunks::<FRAME>().0 {
            self.encode_frame(frame)?;
        }
        // A stream with no audio still needs a packet to carry the end flag.
        if self.held.is_none() {
            self.encode_frame(&[0.0; FRAME])?;
        }
        let last = self.held.take().expect("a packet is always held here");
        self.emit(last, true)?;
        let mut writer = self.packets.into_inner();
        writer.flush()?;
        Ok(writer)
    }
}

/// Reads the `OpusHead` and `OpusTags` packets; returns them with the pre-skip and the serial.
fn read_headers<R: Read + Seek>(
    reader: &mut PacketReader<R>,
) -> Result<(Vec<u8>, Vec<u8>, u64, u32)> {
    let head = reader
        .read_packet_expected()
        .context("failed to read the OpusHead")?;
    if head.data.len() < 19 || !head.data.starts_with(b"OpusHead") {
        bail!("the file does not start with OpusHead");
    }
    let pre_skip = u64::from(u16::from_le_bytes([head.data[10], head.data[11]]));
    let serial = head.stream_serial();
    let tags = reader
        .read_packet_expected()
        .context("failed to read the OpusTags")?;
    Ok((head.data, tags.data, pre_skip, serial))
}

fn granule_ms(granule: u64, pre_skip: u64) -> i64 {
    i64::try_from(granule.saturating_sub(pre_skip) / GRANULE_PER_MS).unwrap_or(i64::MAX)
}

/// Copies an Ogg/Opus stream written by [`OggOpusWriter`] up to the first page whose end
/// reaches `keep_ms` of audio, and ends the stream there (end-of-stream flag on that page).
/// Page-granular: keeps at most one page (~1 s) past the cut. Returns the kept duration in ms
/// and the writer, or `None` when the cut falls in the last page (nothing to drop). A stream
/// that ends without the end-of-stream page before the cut is an error.
pub fn truncate<R: Read + Seek, W: Write>(
    input: R,
    output: W,
    keep_ms: i64,
) -> Result<Option<(i64, W)>> {
    let mut reader = PacketReader::new(input);
    let (head, tags, pre_skip, serial) = read_headers(&mut reader)?;
    let mut writer = PacketWriter::new(output);
    writer.write_packet(head, serial, PacketWriteEndInfo::EndPage, 0)?;
    writer.write_packet(tags, serial, PacketWriteEndInfo::EndPage, 0)?;
    let cut = pre_skip + u64::try_from(keep_ms.max(0)).unwrap_or(0) * GRANULE_PER_MS;
    let mut page: Vec<Vec<u8>> = Vec::new();
    while let Some(packet) = reader
        .read_packet()
        .context("failed to read the Ogg stream")?
    {
        let (last_in_page, last_in_stream) = (packet.last_in_page(), packet.last_in_stream());
        let granule = packet.absgp_page();
        page.push(packet.data);
        if !last_in_page {
            continue;
        }
        if last_in_stream {
            return Ok(None);
        }
        let ends = granule >= cut;
        let count = page.len();
        for (i, data) in page.drain(..).enumerate() {
            let info = match (i + 1 == count, ends) {
                (true, true) => PacketWriteEndInfo::EndStream,
                (true, false) => PacketWriteEndInfo::EndPage,
                _ => PacketWriteEndInfo::NormalPacket,
            };
            // Every packet but the stream's last is one 20 ms frame.
            let packet_granule = granule.saturating_sub((count - 1 - i) as u64 * GRANULE_PER_FRAME);
            writer.write_packet(data, serial, info, packet_granule)?;
        }
        if ends {
            let mut out = writer.into_inner();
            out.flush()?;
            return Ok(Some((granule_ms(granule, pre_skip), out)));
        }
    }
    bail!("the Ogg stream ended without its end-of-stream page")
}

/// Duration of a complete Ogg/Opus stream, in ms, from its last page's granule; a stream that
/// does not end on an end-of-stream page is an error.
pub fn duration_ms<R: Read + Seek>(input: R) -> Result<i64> {
    let mut reader = PacketReader::new(input);
    let (_, _, pre_skip, _) = read_headers(&mut reader)?;
    let mut last = None;
    while let Some(packet) = reader
        .read_packet()
        .context("failed to read the Ogg stream")?
    {
        if packet.last_in_stream() {
            last = Some(packet.absgp_page());
        }
    }
    match last {
        Some(granule) => Ok(granule_ms(granule, pre_skip)),
        None => bail!("the Ogg stream ended without its end-of-stream page"),
    }
}

fn opus_head(pre_skip: u16) -> Vec<u8> {
    let mut head = Vec::with_capacity(19);
    head.extend_from_slice(b"OpusHead");
    head.push(1); // version
    head.push(1); // channels
    head.extend_from_slice(&pre_skip.to_le_bytes());
    head.extend_from_slice(&TARGET_RATE.to_le_bytes()); // original input rate
    head.extend_from_slice(&0i16.to_le_bytes()); // output gain
    head.push(0); // channel mapping: mono/stereo
    head
}

fn opus_tags() -> Vec<u8> {
    let mut tags = Vec::with_capacity(16 + VENDOR.len());
    tags.extend_from_slice(b"OpusTags");
    tags.extend_from_slice(&(VENDOR.len() as u32).to_le_bytes());
    tags.extend_from_slice(VENDOR.as_bytes());
    tags.extend_from_slice(&0u32.to_le_bytes()); // no comments
    tags
}

#[cfg(test)]
mod tests {
    use std::io::Cursor;

    use opus::Decoder;

    use super::*;

    fn sine(freq: f32, amp: f32, samples: usize) -> Vec<f32> {
        (0..samples)
            .map(|i| (i as f32 * freq * std::f32::consts::TAU / TARGET_RATE as f32).sin() * amp)
            .collect()
    }

    /// Frequency energy using the Goertzel algorithm.
    fn goertzel(samples: &[f32], freq: f32) -> f32 {
        let k = 2.0 * (std::f32::consts::TAU * freq / TARGET_RATE as f32).cos();
        let (mut s1, mut s2) = (0.0f32, 0.0f32);
        for x in samples {
            let s0 = x + k * s1 - s2;
            s2 = s1;
            s1 = s0;
        }
        s1 * s1 + s2 * s2 - k * s1 * s2
    }

    struct Decoded {
        pre_skip: u16,
        channels: u8,
        input_rate: u32,
        final_granule: u64,
        audio: Vec<f32>,
        pages_flagged_eos: usize,
    }

    fn decode(bytes: Vec<u8>) -> Decoded {
        let mut reader = ogg::PacketReader::new(Cursor::new(bytes));
        let head = reader.read_packet_expected().unwrap();
        assert_eq!(&head.data[..8], b"OpusHead");
        let tags = reader.read_packet_expected().unwrap();
        assert_eq!(&tags.data[..8], b"OpusTags");

        let mut decoder = Decoder::new(TARGET_RATE, Channels::Mono).unwrap();
        let mut audio = Vec::new();
        let mut final_granule = 0;
        let mut eos = 0;
        let mut buf = vec![0.0f32; 5_760];
        while let Some(packet) = reader.read_packet().unwrap() {
            let n = decoder.decode_float(&packet.data, &mut buf, false).unwrap();
            audio.extend_from_slice(&buf[..n]);
            if packet.last_in_page() {
                final_granule = packet.absgp_page();
            }
            if packet.last_in_stream() {
                eos += 1;
            }
        }
        Decoded {
            pre_skip: u16::from_le_bytes([head.data[10], head.data[11]]),
            channels: head.data[9],
            input_rate: u32::from_le_bytes(head.data[12..16].try_into().unwrap()),
            final_granule,
            audio,
            pages_flagged_eos: eos,
        }
    }

    #[test]
    fn encode_round_trip_preserves_sine_wave_and_duration() {
        let input = sine(440.0, 0.5, TARGET_RATE as usize); // 1 s
        let mut writer = OggOpusWriter::new(Vec::new(), DEFAULT_BITRATE, 7).unwrap();
        for chunk in input.chunks(123) {
            writer.write(chunk).unwrap();
        }
        let bytes = writer.finish().unwrap();
        let out = decode(bytes);

        assert_eq!(out.channels, 1);
        assert_eq!(out.input_rate, 16_000);
        assert!(out.pre_skip > 0);
        assert_eq!(out.pages_flagged_eos, 1);
        // The granule duration is exact: (granule - pre_skip) / 48 kHz = 1 s.
        assert_eq!(out.final_granule - u64::from(out.pre_skip), 48_000);

        // Remove pre-skip (at 16 kHz) and compare the content.
        let skip = usize::from(out.pre_skip) / 3;
        let audio = &out.audio[skip..skip + input.len()];
        let rms = (audio.iter().map(|s| s * s).sum::<f32>() / audio.len() as f32).sqrt();
        assert!((0.25..0.45).contains(&rms), "RMS {rms}");
        let tone = goertzel(&audio[1_600..14_400], 440.0);
        let off = goertzel(&audio[1_600..14_400], 1_000.0);
        assert!(tone > off * 100.0, "440 Hz {tone} vs 1 kHz {off}");
    }

    #[test]
    fn encode_stays_in_opus_speech_range() {
        // 10 s of synthetic speech: two modulated sine waves and light noise.
        let mut seed = 1u32;
        let samples: Vec<f32> = (0..TARGET_RATE as usize * 10)
            .map(|i| {
                seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                let noise = (seed >> 8) as f32 / (1u32 << 24) as f32 - 0.5;
                let t = i as f32 / TARGET_RATE as f32;
                let env = (t * 3.0 * std::f32::consts::TAU).sin().abs();
                env * (0.3 * (t * 220.0 * std::f32::consts::TAU).sin()
                    + 0.15 * (t * 1_300.0 * std::f32::consts::TAU).sin())
                    + 0.02 * noise
            })
            .collect();
        let mut writer = OggOpusWriter::new(Vec::new(), DEFAULT_BITRATE, 1).unwrap();
        writer.write(&samples).unwrap();
        let bytes = writer.finish().unwrap();
        let per_second = bytes.len() / 10;
        // 24 kbps = 3,000 B/s; allow VBR variation and Ogg overhead.
        assert!((1_500..4_500).contains(&per_second), "{per_second} B/s");
    }

    fn three_seconds() -> Vec<u8> {
        let mut writer = OggOpusWriter::new(Vec::new(), DEFAULT_BITRATE, 5).unwrap();
        writer
            .write(&sine(440.0, 0.4, TARGET_RATE as usize * 3))
            .unwrap();
        writer.finish().unwrap()
    }

    #[test]
    fn truncate_ends_the_stream_on_the_page_past_the_cut() {
        let original = three_seconds();
        assert_eq!(duration_ms(Cursor::new(original.clone())).unwrap(), 3_000);

        let (kept, bytes) = truncate(Cursor::new(original.clone()), Vec::new(), 1_000)
            .unwrap()
            .expect("a cut 2 s before the end drops pages");
        assert!((1_000..=2_100).contains(&kept), "kept {kept} ms");
        assert!(bytes.len() < original.len());
        assert_eq!(duration_ms(Cursor::new(bytes.clone())).unwrap(), kept);
        let out = decode(bytes);
        assert_eq!(out.pages_flagged_eos, 1);
        assert_eq!(
            (out.final_granule - u64::from(out.pre_skip)) / GRANULE_PER_MS,
            u64::try_from(kept).unwrap()
        );
    }

    #[test]
    fn truncate_in_the_last_page_drops_nothing() {
        let original = three_seconds();
        assert!(truncate(Cursor::new(original.clone()), Vec::new(), 3_000)
            .unwrap()
            .is_none());
        assert!(truncate(Cursor::new(original), Vec::new(), 60_000)
            .unwrap()
            .is_none());
    }

    #[test]
    fn truncate_refuses_a_stream_without_its_end() {
        let original = three_seconds();
        // Drop the last page (the end-of-stream one): a recording interrupted mid-write.
        let cut = original.len() - 200;
        assert!(truncate(Cursor::new(original[..cut].to_vec()), Vec::new(), 60_000).is_err());
        assert!(duration_ms(Cursor::new(original[..cut].to_vec())).is_err());
    }

    #[test]
    fn empty_stream_still_closes_validly() {
        let writer = OggOpusWriter::new(Vec::new(), DEFAULT_BITRATE, 3).unwrap();
        let out = decode(writer.finish().unwrap());
        assert_eq!(out.pages_flagged_eos, 1);
        assert_eq!(out.final_granule, u64::from(out.pre_skip));
    }

    #[test]
    fn pages_are_flushed_during_recording() {
        let mut writer = OggOpusWriter::new(Vec::new(), DEFAULT_BITRATE, 9).unwrap();
        let headers = writer.packets.inner().len();
        writer
            .write(&sine(300.0, 0.4, TARGET_RATE as usize * 2))
            .unwrap();
        // Two seconds close at least one 1 s page before `finish`.
        assert!(writer.packets.inner().len() > headers);
    }
}
