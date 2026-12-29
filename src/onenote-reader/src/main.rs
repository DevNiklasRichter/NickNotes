//! Reads OneNote files for the NickNotes import. Runs as its own short-lived process, so that a
//! damaged file costs only itself. Writes only into the output folder and has no network code.
//!
//!   onenote-reader unpack <notebook.onepkg> <output folder>
//!   onenote-reader read   <section.one>     <output folder>

mod section;
mod unpack;

use std::alloc::{GlobalAlloc, Layout, System};
use std::path::Path;
use std::process::ExitCode;
use std::sync::atomic::{AtomicUsize, Ordering};

/// Upper bound for the heap of one run.
const MAX_MEMORY: usize = 2 * 1024 * 1024 * 1024;

struct Capped;

static USED: AtomicUsize = AtomicUsize::new(0);

// SAFETY: every request is passed on to the system allocator unchanged, or refused with null,
// which the standard library treats as "out of memory".
unsafe impl GlobalAlloc for Capped {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        if USED
            .fetch_add(layout.size(), Ordering::Relaxed)
            .saturating_add(layout.size())
            > MAX_MEMORY
        {
            USED.fetch_sub(layout.size(), Ordering::Relaxed);
            return std::ptr::null_mut();
        }
        unsafe { System.alloc(layout) }
    }

    unsafe fn dealloc(&self, pointer: *mut u8, layout: Layout) {
        USED.fetch_sub(layout.size(), Ordering::Relaxed);
        unsafe { System.dealloc(pointer, layout) }
    }
}

#[global_allocator]
static ALLOCATOR: Capped = Capped;

fn main() -> ExitCode {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let result = match args.as_slice() {
        [command, source, output] if command == "unpack" => {
            unpack::unpack(Path::new(source), Path::new(output))
        }
        [command, source, output] if command == "read" => {
            section::read(Path::new(source), Path::new(output))
        }
        _ => Err("usage: onenote-reader unpack|read <file> <output folder>".into()),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            eprintln!("{message}");
            ExitCode::FAILURE
        }
    }
}
