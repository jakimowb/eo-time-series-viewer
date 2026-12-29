---
name: eotsv-development
description: Develop, debug, review, and test the EO Time Series Viewer (EOTSV) QGIS plugin in this repository. Use for Python and Qt changes involving raster time series, map views, profiles, labeling, processing, project persistence, or plugin setup and packaging.
---

# EO Time Series Viewer development

Run commands from the repository root. Start with the affected feature and its nearest `tests/test_*.py` module.
Check `git status --short` before editing. Keep unrelated work, generated files, and submodule revisions out of the diff.

## Find the owning code

The root `__init__.py` exposes QGIS's `classFactory(iface)`. The paths below are relative to `eotimeseriesviewer/`.

| Area | Start here |
| --- | --- |
| Plugin startup and teardown | `eotimeseriesviewerplugin.py` handles QGIS actions and viewer creation. Package `__init__.py` holds `initAll()`, `unloadAll()`, resources, and provider registration. |
| Main window and coordination | `main.py` contains `EOTimeSeriesViewerUI` and the singleton `EOTimeSeriesViewer`. See `docks.py` for dock integration. |
| Raster ingestion | `dateparser.py` extracts dates. `sensors.py` handles sensor identity. `timeseries/source.py` defines `TimeSeriesSource` and `TimeSeriesDate`. |
| Time series model | `timeseries/timeseries.py` implements the Qt item model. Its sibling `tasks.py` handles loading and overlap checks, and `widgets.py` presents the model. |
| Maps | `mapvisualization.py` coordinates `MapWidget` and `MapView`. Look in `mapcanvas.py` for individual canvases, `mapvis/tasks.py` for layer loading, and `maplayerproject.py` for layer ownership. |
| Profiles | `temporalprofile/temporalprofile.py` handles fields, data, and sampling. See `visualization.py`, `datetimeplot.py`, and `plotsettings.py` in that directory for display. `derivedplotdataitems/` handles derived plots. |
| Other features | `labeling/` contains attribute editing and quick labels. `settings/` contains preferences and their UI. `processing/` contains QGIS algorithms. `stackedbandinput.py` and `virtualrasters.py` handle stacks and VRTs. |

At the repository root, `example/` supplies fixtures, `doc/source/` contains user documentation, and
`scripts/create_plugin.py` builds the plugin. Keep `scripts/load_eotsv_profiles.py` usable without QGIS.
CI tests that path separately in `tests/test_gdal_only_profileloading.py`.

## Preserve project behavior

- Keep viewer layers in `viewer.project()`, the internal `EOTimeSeriesViewerProject`. The host
  `QgsProject.instance()` has a separate lifetime. Manage the viewer's host project signal connections in
  `connectProject()` and `disconnectProject()` in `main.py`. Repeated calls must be safe and leave other listeners intact.
- When changing saved state, trace `onWriteProject()` and `onReadProject()` through the relevant `asMap()` and
  `fromMap()` methods. Preserve existing keys and sensor IDs. Test reading old data with new fields absent and
  saving and reopening a project.
- For model changes, pair Qt begin/end notifications and test the visible model after inserts, removals, or resets.
  Keep widget and live project changes on the GUI thread. Follow nearby `QgsTask` or `EOTSVTask` patterns for
  cancellation, progress, and completion. Check what happens if the viewer closes during loading.
- For raster changes, check CRS, extent, no-data handling, band numbering, and date precision where relevant.
  Test both GDAL and QGIS paths when they share a data format.

## Python and Qt style

- Follow `tox.ini` and neighboring code. Use four spaces, a 120-character line limit, descriptive type hints,
  and single-quoted strings where practical. Keep existing Qt method names and signal signatures. Use
  `PascalCase` for classes, local conventions such as `camelCase` for Qt methods and `snake_case` for helpers.
  Avoid renaming existing `m...` members, `sig...` signals, or public parameters during unrelated edits.
- Import Qt through `qgis.PyQt`, using scoped enums such as `Qt.ItemDataRole.DisplayRole`. Check the QGIS
  versions in `.github/workflows/run-tests.yml` and the environment in `.conda/eotsv.yml` before using new APIs.
- Write runtime checks inline. Raise `TypeError` for wrong types, `ValueError` for invalid values, `IndexError`
  for invalid indices, and specific filesystem or runtime exceptions for failed operations. Identify the failing
  input or operation. Avoid production `assert`, `validation.require`, `require_instance`, and equivalent wrappers.
  Evaluate operations with side effects once. Catch only expected exceptions and preserve useful error context.
- Edit Designer forms in `ui/*.ui` and resources in `ui/eotsv_resources.qrc`. Check Python references to object
  names and signal bindings. Regenerate `*_rc.py` files from source. Treat `qgispluginsupport/` as a separate
  Git submodule and check its existing QPS utilities before duplicating functionality.

## Set up and verify

Use a Python environment that can import QGIS, GDAL, and the project's Qt bindings together. For a fresh Conda
environment use `conda env create -f .conda/eotsv.yml`. If imports or raster fixtures fail, check
`git submodule status --recursive` and `git lfs status`. A fresh clone may need
`git submodule update --init --recursive` and `git lfs pull`.

For local resource compilation use `python scripts/setup_repository.py --resources` in the activated environment.
Without flags the script also downloads and replaces QGIS resources.

Use focused headless tests first. This example works from a shell with the `eotsv` Conda environment installed.

```bash
CI=True QT_QPA_PLATFORM=offscreen PYQTGRAPH_QT_LIB=PyQt6 QGIS_CONTINUOUS_INTEGRATION_RUN=true \
  conda run -n eotsv python -m pytest -q tests/test_dateparser.py tests/test_project.py::TestProjectIO::test_project_connections
```

- Select tests for the changed behavior. For QGIS tests follow nearby uses of `start_app()`, `initAll()`, and
  `EOTSVTestCase` in `eotimeseriesviewer/tests.py` and `tests/`. Use unittest assertions, including
  `self.assertRaises(...)` for invalid input. Use `taskManagerProcessEvents()` when waiting for tasks.
  Close a created viewer in `finally` so it is gone before `EOTSVTestCase.tearDown()` checks the singleton.
- In unit tests, use `self.createTestOutputDirectory()` instead of `tempfile.TemporaryDirectory()`.
  The helper returns a `Path`. Use `cleanup=True` when the test requires an empty directory.
- For broader runs, `scripts/runtests.sh` sets headless CI flags and clears `test-outputs/` and `test-reports/`.
  Use direct pytest commands to preserve existing outputs. Check skipped tests before claiming GUI coverage.
- Run `python -m flake8` on changed Python files in the activated environment and `git diff --check`.
  For assertion changes run `python -m bandit -r -t B101 eotimeseriesviewer`. Report failures and untested paths.
