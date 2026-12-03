//! Field diagnostics: prints the OS signal snapshot, its classification and the meeting title
//! derived from the window titles every second (on Windows, hop between two Teams meetings to see
//! the title change).
//!
//!     cargo run --manifest-path desktop/Cargo.toml -p eclume-detect --example signals -- 10

use std::time::Duration;

use eclume_detect::{classify, meeting_title, SignalSource, SystemSignals};

fn main() {
    let seconds: u64 = std::env::args()
        .nth(1)
        .and_then(|arg| arg.parse().ok())
        .unwrap_or(10);
    let mut signals = SystemSignals::new();
    for _ in 0..seconds {
        match signals.snapshot() {
            Ok(snapshot) => {
                let app = classify(&snapshot);
                let title = app.and_then(|app| meeting_title(app, &snapshot.window_titles));
                println!("{app:?} {title:?} ← {snapshot:?}");
            }
            Err(err) => println!("error: {err:#}"),
        }
        std::thread::sleep(Duration::from_secs(1));
    }
}
