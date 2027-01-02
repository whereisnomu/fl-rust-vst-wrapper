# Local changes

Source is `crates/vst-audio-worker-sys` from `115dkk/vst-audio` at
`126cee594d2ace9378408e67b0813e32a42237b3`. The original license files and
NOTICE are retained. The client, protocol, worker runtime and worker-sys are
patched locally from the pinned Git source. The protocol and worker runtime
carry the tail-length notification used by the wrapper.

The VST3 host exposes the processor's tail length under the existing control
lock after configuration. The worker reports it after preparation and state
restoration. For offline VST3 processing, the audio thread flags successfully
processed parameter changes and the main thread refreshes the tail under the
existing admission gate; notifications are asynchronous. Realtime automation,
GUI-only changes and timely host re-query remain unverified. An unknown VST2
tail currently maps to zero at the VST3 shell boundary.

The manifest replaces workspace inheritance with equivalent pinned dependencies.
On Windows, `vst3.rs` defers the initial size query when `getSize` returns
`E_UNEXPECTED`. It creates a temporary parent at 800 by 600 or the saved size, attaches the view,
then queries and validates the real size. Other errors remain errors. The
normal pre-attachment path is unchanged. This compatibility change requires
testing with actual plug-in editors and may be removed when upstream supports it.

For a separate VST3 controller reporting no parameters after connection,
transfer the initial component state through a bounded, rewound stream before
enumeration. This fixes editor attachment for the Roland regression set.
Remember the editor's size request during attachment at scaled DPI. Pump
Windows messages on idle even after closing a VST2 or VST3 editor, so that
hidden thread windows do not stall the host's shared input queue.

On the five tested Roland TR VST3 class IDs, the stereo-only request for
an 8 or 12 pair instrument keeps the other outputs active in private scratch
buffers. Without them the main pair is silent. During offline processing,
run 10 ms with transport stopped before the first block to avoid a late first
attack. No events are consumed and only the main pair crosses the process
boundary. Explicit multi-output requests and other classes are unaffected.

The Roland D-50 stereo VST3 class also uses stopped processing for offline
exports only, with 100 ms of discarded audio. In the FL 26 paired test,
10 ms still suppressed the first note. No bus changes are made for D-50.

Transport validity and presence are carried in the local ring wire format
(protocol major 6). VST3 forwards valid flags and absent context; VST2 time
flags reflect the supplied validity bits. End-to-end FL verification remains
open under FL-023. Shell and worker must be updated together.
