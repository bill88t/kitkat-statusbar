# Project standards

- Follow test-driven development: write a failing focused test, run it, implement the smallest behavior, rerun focused and full tests.
- Edit only files owned by your assignment. Preserve unrelated work and never stage, commit, push, install, or package-build.
- Keep runtime Python dependencies minimal; standard library first, GTK3/GObject/gtk-layer-shell only for the Wayland UI.
- Keep configuration in TOML. Avoid hidden environment-specific defaults; surface invalid settings clearly.
- Use subprocess argument arrays, never shell=True. Bound subprocess timeouts and handle missing commands.
- No polling faster than necessary; keep GUI refresh responsive and low overhead.
- Keep comments sparse and document only non-obvious constraints.
- Report what is implemented, tests actually run, and known gaps honestly.
