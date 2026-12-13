//! The last dictation clip that was not delivered, kept so the person can retry without speaking
//! again (spec 628, epic holetz/eclume#630).
//!
//! It is audio of what the person said, so it lives in memory only: never written to disk, dropped
//! when a dictation is delivered, a new one starts, dictation is turned off, [`KEEP_FOR_MS`] pass
//! or the app quits. The clock is the caller's, so the lifetime is tested without waiting.

use crate::clip::Clip;

/// How long an undelivered clip stays retryable: 10 minutes.
pub const KEEP_FOR_MS: u64 = 10 * 60 * 1000;
/// A cancelled dictation at least this long offers "Desfazer"; a shorter one is a slip of the key.
pub const UNDO_MIN_MS: u64 = 5_000;

/// An undelivered clip with the slot it was dictated for.
#[derive(Clone, Debug, PartialEq)]
pub struct Kept {
    pub clip: Clip,
    /// 1 is the raw text, 2 to 9 a template slot: the template is looked up again on retry.
    pub slot: u8,
    kept_at_ms: u64,
}

/// Holds at most one [`Kept`] clip.
#[derive(Debug, Default)]
pub struct Keeper {
    kept: Option<Kept>,
}

impl Keeper {
    /// Keeps `clip`, replacing any older one, and returns whether it was kept: a clip with no
    /// audio to send is not.
    pub fn keep(&mut self, clip: Clip, slot: u8, now_ms: u64) -> bool {
        if clip.duration_ms() < crate::clip::MIN_CLIP_MS {
            return false;
        }
        self.kept = Some(Kept {
            clip,
            slot,
            kept_at_ms: now_ms,
        });
        true
    }

    /// Whether a clip is kept and not expired; an expired one is dropped.
    pub fn has(&mut self, now_ms: u64) -> bool {
        self.expire(now_ms);
        self.kept.is_some()
    }

    /// Hands the clip over for a retry, leaving nothing kept: a retry that fails keeps it again.
    pub fn take(&mut self, now_ms: u64) -> Option<Kept> {
        self.expire(now_ms);
        self.kept.take()
    }

    /// Drops the clip: delivered, a new dictation, dictation off.
    pub fn clear(&mut self) {
        self.kept = None;
    }

    /// Drops the clip once [`KEEP_FOR_MS`] passed since it was kept; returns whether it did.
    pub fn expire(&mut self, now_ms: u64) -> bool {
        let expired = self
            .kept
            .as_ref()
            .is_some_and(|kept| now_ms.saturating_sub(kept.kept_at_ms) >= KEEP_FOR_MS);
        if expired {
            self.kept = None;
        }
        expired
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::clip::Ended;
    use crate::wav;

    fn clip(ms: u64) -> Clip {
        Clip {
            samples: vec![0.1; (ms * u64::from(wav::RATE) / 1000) as usize],
            ended: Ended::Released,
        }
    }

    #[test]
    fn kept_clip_is_retried_once_with_its_slot() {
        let mut keeper = Keeper::default();
        assert!(!keeper.has(0));
        assert!(keeper.keep(clip(2_000), 3, 1_000));
        assert!(keeper.has(1_000));
        let taken = keeper.take(2_000).expect("a kept clip");
        assert_eq!(taken.slot, 3);
        assert_eq!(taken.clip, clip(2_000));
        assert!(!keeper.has(2_000), "a take leaves nothing kept");
        assert!(keeper.take(2_000).is_none());
    }

    #[test]
    fn kept_clip_is_replaced_by_the_next_and_dropped_by_clear() {
        let mut keeper = Keeper::default();
        keeper.keep(clip(1_000), 1, 0);
        keeper.keep(clip(2_000), 2, 10);
        assert_eq!(keeper.take(20).map(|kept| kept.slot), Some(2));
        keeper.keep(clip(1_000), 1, 0);
        keeper.clear();
        assert!(
            !keeper.has(1),
            "delivery, a new dictation or dictation off clears it"
        );
    }

    #[test]
    fn kept_clip_expires_after_ten_minutes() {
        let mut keeper = Keeper::default();
        keeper.keep(clip(1_000), 1, 5_000);
        assert!(!keeper.expire(5_000 + KEEP_FOR_MS - 1));
        assert!(keeper.has(5_000 + KEEP_FOR_MS - 1));
        assert!(
            keeper.expire(5_000 + KEEP_FOR_MS),
            "exactly 10 minutes is over"
        );
        assert!(!keeper.has(5_000 + KEEP_FOR_MS));
        keeper.keep(clip(1_000), 1, 0);
        assert!(
            keeper.take(KEEP_FOR_MS).is_none(),
            "an expired clip is not handed over"
        );
        // A clock that went back never expires anything early.
        keeper.keep(clip(1_000), 1, 9_000);
        assert!(keeper.has(1_000));
    }

    #[test]
    fn kept_clip_without_audio_is_not_kept() {
        let mut keeper = Keeper::default();
        assert!(!keeper.keep(clip(100), 1, 0));
        assert!(!keeper.keep(
            Clip {
                samples: vec![],
                ended: Ended::Cancelled
            },
            1,
            0
        ));
        assert!(!keeper.has(0));
    }

    #[test]
    fn kept_cancelled_clip_is_still_retryable() {
        let mut keeper = Keeper::default();
        let cancelled = Clip {
            ended: Ended::Cancelled,
            ..clip(6_000)
        };
        assert!(keeper.keep(cancelled, 2, 0));
        assert!(keeper.take(1).is_some());
    }
}
