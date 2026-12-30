# Local changes

Source is `crates/vst-audio-worker-sys` from `115dkk/vst-audio` at
`126cee594d2ace9378408e67b0813e32a42237b3`. The original license files and
NOTICE are retained. Cargo patches only this crate from the pinned Git source.

The manifest replaces workspace inheritance with equivalent pinned dependencies.
On Windows, `vst3.rs` defers the initial size query when `getSize` returns
`E_UNEXPECTED`. It creates a temporary parent at 800 by 600 or the saved size, attaches the view,
then queries and validates the real size. Other errors remain errors. The
normal pre-attachment path is unchanged. This compatibility change requires
testing with actual plug-in editors and may be removed when upstream supports it.
