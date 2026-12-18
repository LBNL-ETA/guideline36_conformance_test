# Release Notes

## v0.2.0-dev

Released on xx/xx/xxxx.

- Made binary and multistate variable conversions between test runner and device two-way.  This is for [#46](https://github.com/LBNL-ETA/guideline36_conformance_test/issues/46).
- Added automated CI testing via github actions.  This is for [#54](https://github.com/LBNL-ETA/guideline36_conformance_test/issues/54).
- Added versioning managed by pixi.  This is for [#67](https://github.com/LBNL-ETA/guideline36_conformance_test/issues/67).
- Added persistent testing across test blocks (skipping the remainder of a failed block and continuing with subsequent blocks), `start_block` and `single_block` configuration options.  Also added `test_block`/`test_step` columns in result CSVs (with `step` renamed to `marker` in `*_test_times.csv` and corresponding visualization updates).  This is for [#60](https://github.com/LBNL-ETA/guideline36_conformance_test/issues/60).

## v0.1.0

Released on 10/1/2026.

This is an initial development release.