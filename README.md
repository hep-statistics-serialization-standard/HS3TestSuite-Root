# HS3TestSuite — RooFit reference backend

Build recipe for the RooFit reference-backend Docker image used by [HS3TestSuite](https://github.com/hep-statistics-serialization-standard/HS3TestSuiteCode).
Not a library — it produces a container with ROOT/RooFit plus the two things the suite's fixture-generation CI looks for, as specified by the [reference-backend contract](https://github.com/hep-statistics-serialization-standard/HS3TestSuiteCode/blob/master/docs/reference-backend-contract.md).

| File | Role |
| --- | --- |
| `roofit.Dockerfile` | The product: ROOT base + backend plugin + `generate-fixtures` |
| `.github/workflows/build-image.yaml` | Manual build + push to GHCR |
| `roofit_backend.py` | RooFit implementation of the backend contract |
| `generate-fixtures.sh` | The `generate-fixtures` executable CI requires |

## The two seams

**`generate-fixtures` on `$PATH`.** CI starts a job container from the image reference in a fixture's `metadata.json: reference_backend`, then `docker exec`s `generate-fixtures <fixture-dir>`. 
GitHub Actions never runs a job container's `ENTRYPOINT`, so this must be a real executable. It writes `expected.json` and *extends* `manifest.json`. 
The wrapper just forwards to the suite's own tool, vendored in the workspace at `.hs3suite/`, so `GITHUB_WORKSPACE` must be set. Since `reference_backend` is used directly as an image ref, pin `...@sha256:...` rather than a tag.

**The `hs3suite_backend` plugin.** Upstream does `from hs3suite_backend import HS3TestSuiteBackend`. `roofit.Dockerfile` installs `roofit_backend.py` as `/opt/hs3testsuite/hs3suite_backend.py` and puts that dir on `PYTHONPATH`. 
**Both names are load-bearing**: `generate-fixtures` relies on these defaults, so if the installed module or the class is renamed, the suite cannot find the plugin and exits with code 2. (`--backend module:Class` and `$HS3SUITE_BACKEND` select another name by hand.)

## Editing `roofit_backend.py`

- `twice_delta_nll_scan` reports `2 * (NLL(point) - NLL(reference))`; the subtraction cancels backend-dependent constant NLL offsets. The NLL is built once and re-evaluated by mutating vars in place; `EvalBackend("legacy")` and `NumCPU(1)` are pinned.
- `suppress_root_output()` dups fds 1/2 to `/dev/null`, because ROOT's C++ diagnostics bypass `RooMsgService` and `redirect_stdout` alike. New ROOT calls that print go inside.
- `importJSON`/`exportJSON` signal failure by *returning false*. `upconvert` must raise, never write a partial file — its `output_path` is moved over the fixture on clean return.
- `RooConstVar` parameters in a `reference_point` are skipped, not raised on: HS3 legitimately serializes fixed values that way. A `RooConstVar` among the `scan_parameters` raises — scanning it would freeze zeros.
- PyROOT null pointers are falsy but not `None`: test lookups with `if not obj`.

## Build

```bash
docker build --platform linux/amd64 -f roofit.Dockerfile --build-arg ROOT_TAG=v6-40-04 -t hs3testsuite-roofit:v6-40-04 .
```

The base is `registry.cern.ch/hs3-root/root-release:<ROOT_TAG>` (public, built by `hs3-docker-files` on gitlab.cern.ch; tags are ROOT release tags like `v6-40-04` and are immutable per Harbor policy). On top of it the image installs `python3-jsonschema`, which the suite runner needs.

## Run the suite

With checkouts of the fixtures and of the suite next to this one:

```bash
docker run --rm -v "$PWD/../HS3TestFixtures":/work:ro -v "$PWD/../HS3TestSuiteCode":/suite:ro hs3testsuite-roofit:v6-40-04 \
  sh -c 'PYTHONPATH=/suite:$PYTHONPATH python3 -m hs3suite run --root /work'
```

Extend `PYTHONPATH` inside the container as shown; `docker run -e PYTHONPATH=...` replaces the image's value, which is where both the plugin and ROOT are found.

To publish, run the *Build image* workflow from the Actions tab with a `root_tag`. It pushes `ghcr.io/hep-statistics-serialization-standard/hs3testsuite-roofit:<tag>` and prints the digest in the job summary. Pin fixtures to that `@sha256:` digest, since fixtures pin the exact image that generated them.
