from __future__ import annotations

from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import sys
from typing import Any


def load_json(path: Path) -> Any:
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


class RooFitBackend:
    name = "roofit"

    def __init__(self) -> None:
        import ROOT  # type: ignore

        self.ROOT = ROOT
        ROOT.gROOT.SetBatch(True)
        ROOT.gErrorIgnoreLevel = ROOT.kFatal
        ROOT.RooMsgService.instance().setGlobalKillBelow(ROOT.RooFit.FATAL)

    def load_workspace(self, path: Path):
        ws = self.ROOT.RooWorkspace("hs3suite_ws")
        tool = self.ROOT.RooJSONFactoryWSTool(ws)
        with suppress_root_output():
            # importJSON reports some failures by returning false instead of raising.
            if not tool.importJSON(str(path)):
                raise RuntimeError(f"RooFit importJSON failed for {path}")
        return ws

    def apply_parameter_point(self, workspace, name: str, hs3_path: Path) -> None:
        # RooJSONFactoryWSTool imports every parameter point as a snapshot.
        with suppress_root_output():
            if not workspace.loadSnapshot(name):
                raise AssertionError(f"parameter point {name!r} not found")

    def upconvert(
        self, input_path: Path, output_path: Path, *, verbose: bool = False
    ) -> None:
        workspace = self.ROOT.RooWorkspace("hs3suite_upconvert_ws")
        tool = self.ROOT.RooJSONFactoryWSTool(workspace)
        with nullcontext() if verbose else suppress_root_output():
            if not tool.importJSON(str(input_path)):
                raise RuntimeError(f"RooFit importJSON failed for {input_path}")
            if not tool.exportJSON(str(output_path)):
                raise RuntimeError(f"RooFit exportJSON failed for {output_path}")

    def structure(self, workspace) -> dict[str, list[str]]:
        # RooWorkspace keeps resolution models in a category of their own: allPdfs()
        # and allFunctions() both leave them out. HS3 lists them under distributions
        # (a RooAddModel, as "mixture_model") or under functions (a RooGaussModel, as
        # "gauss_model_function"), so they are reported under both.
        models = [obj.GetName() for obj in workspace.allResolutionModels()]
        return {
            "pdfs": sorted([obj.GetName() for obj in workspace.allPdfs()] + models),
            "functions": sorted([obj.GetName() for obj in workspace.allFunctions()] + models),
            "data": sorted(obj.GetName() for obj in workspace.allData()),
        }

    def run_structure_check(self, workspace, check: dict[str, Any]) -> None:
        actual = self.structure(workspace)
        target = check.get("target", {})
        for key in ("pdfs", "functions", "data"):
            required = set(target.get(key, []))
            missing = required.difference(actual[key])
            if missing:
                raise AssertionError(f"missing {key}: {sorted(missing)}")

    def run_twice_delta_nll_scan(self, workspace, check: dict[str, Any], hs3_path: Path) -> list[float]:
        target = check["target"]
        pairs = self._resolve_target_pairs(target, hs3_path)
        pdf_data_objs = []
        for pdf_name, data_name in pairs:
            # A PyROOT null pointer is falsy but is not None.
            pdf = workspace.pdf(pdf_name)
            if not pdf:
                raise AssertionError(f"PDF {pdf_name!r} not found")
            data = workspace.data(data_name)
            if not data:
                raise AssertionError(f"data {data_name!r} not found")
            pdf_data_objs.append((pdf, data))

        self._apply_parameter_point(workspace, check["reference_point"])
        with suppress_root_output():
            nlls = [
                pdf.createNLL(
                    data,
                    self.ROOT.RooFit.NumCPU(1),
                    self.ROOT.RooFit.EvalBackend("legacy"),
                    *self._model_config_args(workspace, pdf),
                )
                for pdf, data in pdf_data_objs
            ]
            if len(nlls) == 1:
                combined_nll = nlls[0]
            else:
                arglist = self.ROOT.RooArgList()
                for nll in nlls:
                    arglist.add(nll)
                combined_nll = self.ROOT.RooAddition(
                    "hs3suite_combined_nll", "hs3suite combined NLL", arglist
                )
            reference = float(combined_nll.getVal())

        values = []
        scan_parameters = check["scan_parameters"]
        for point in check["scan_points"]:
            self._apply_parameter_point(workspace, check["reference_point"])
            self._apply_parameter_point(
                workspace, dict(zip(scan_parameters, point, strict=True)), scanned=True
            )
            with suppress_root_output():
                values.append(2.0 * (float(combined_nll.getVal()) - reference))
        return values

    def _model_config_args(self, workspace, pdf) -> list[Any]:
        """The parts of the likelihood that a ModelConfig of the pdf holds besides pdf and data.

        Without them the NLL lacks the external constraints (e.g. the regularization of an
        unfolding) and normalizes the constraint terms over their parameters.
        """
        for obj in workspace.allGenericObjects():
            if obj.InheritsFrom("RooStats::ModelConfig") and obj.GetPdf() and obj.GetPdf().GetName() == pdf.GetName():
                globs = obj.GetGlobalObservables()
                # Given even if there are none, or the external constraints are normalized over their parameters.
                args = [self.ROOT.RooFit.GlobalObservables(globs if globs else self.ROOT.RooArgSet())]
                constraints = obj.GetExternalConstraints()
                if constraints and constraints.size() > 0:
                    args.append(self.ROOT.RooFit.ExternalConstraints(constraints))
                return args
        return []

    def run_pdf_scan(self, workspace, check: dict[str, Any], hs3_path: Path) -> list[float]:
        target = check["target"]
        pdf = workspace.pdf(target["pdf"])
        if not pdf:
            raise AssertionError(f"PDF {target['pdf']!r} not found")
        norm_set = self.ROOT.RooArgSet()
        for name in target["observables"]:
            observable = workspace.var(name)
            if not observable:
                raise AssertionError(f"observable {name!r} not found or not a variable")
            norm_set.add(observable)
        return self._scan(workspace, check, lambda: float(pdf.getVal(norm_set)))

    def run_function_scan(self, workspace, check: dict[str, Any], hs3_path: Path) -> list[float]:
        name = check["target"]["function"]
        func = workspace.function(name) or workspace.arg(name)
        if not func:
            raise AssertionError(f"function {name!r} not found")
        if isinstance(func, self.ROOT.RooAbsPdf) and not isinstance(
            func, self.ROOT.RooResolutionModel
        ):
            # workspace.function() also finds pdfs, whose raw value is unnormalised.
            # A resolution model is a pdf class too, but HS3 lists it as a function.
            raise AssertionError(f"{name!r} is a pdf; scan it with a pdf_scan, which normalises it")
        # A RooAbsReal carries no normalisation, so its raw value is already comparable.
        return self._scan(workspace, check, lambda: float(func.getVal()))

    def _scan(self, workspace, check: dict[str, Any], evaluate) -> list[float]:
        """Evaluate ``evaluate`` at each scan point, re-applying the reference point first."""
        values: list[float] = []
        scan_parameters = check["scan_parameters"]
        for point in check["scan_points"]:
            self._apply_parameter_point(workspace, check["reference_point"])
            self._apply_parameter_point(
                workspace, dict(zip(scan_parameters, point, strict=True)), scanned=True
            )
            with suppress_root_output():
                values.append(evaluate())
        return values

    def _resolve_target_pairs(self, target: dict[str, Any], hs3_path: Path) -> list[tuple[str, str]]:
        if "likelihood" in target:
            payload = load_json(hs3_path)
            name = target["likelihood"]
            entry = next(
                (e for e in payload.get("likelihoods", []) if e.get("name") == name), None
            )
            if entry is None:
                raise AssertionError(f"likelihood {name!r} not found in {hs3_path}'s 'likelihoods' section")
            distributions = entry["distributions"]
            data = entry["data"]
            if len(distributions) != len(data):
                raise AssertionError(f"likelihood {name!r}: distributions/data length mismatch")
            return list(zip(distributions, data, strict=True))
        return [(target["pdf"], target["data"])]

    def _apply_parameter_point(
        self, workspace, values: dict[str, float], *, scanned: bool = False
    ) -> None:
        """Set ``values``; ``scanned`` says they are scan coordinates, not the reference.

        A reference point legitimately lists constants, which HS3 serialises like any
        other value and RooFit imports as RooConstVar: there is nothing to set. A scan
        over a constant would evaluate the same point every time and freeze zeros.
        """
        for name, value in values.items():
            var = workspace.var(name)
            if not var:
                var = workspace.arg(name)
                if not var:
                    raise AssertionError(f"parameter {name!r} not found")
                if isinstance(var, self.ROOT.RooConstVar):
                    if scanned:
                        raise AssertionError(
                            f"scan parameter {name!r} is a RooConstVar and cannot be varied"
                        )
                    continue
                raise AssertionError(
                    f"parameter {name!r} is a {var.ClassName()}, not settable!"
                )
            var.setVal(float(value))

# enable falling back to default backend class name
HS3TestSuiteBackend = RooFitBackend


@contextmanager
def suppress_root_output():
    """Suppress noisy C++ diagnostics that bypass RooMsgService."""

    sys.stdout.flush()
    sys.stderr.flush()
    devnull_fd = os.open(os.devnull, os.O_WRONLY)
    stdout_fd = os.dup(1)
    stderr_fd = os.dup(2)
    try:
        os.dup2(devnull_fd, 1)
        os.dup2(devnull_fd, 2)
        yield
    finally:
        os.dup2(stdout_fd, 1)
        os.dup2(stderr_fd, 2)
        os.close(stdout_fd)
        os.close(stderr_fd)
        os.close(devnull_fd)
