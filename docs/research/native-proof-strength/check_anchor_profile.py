"""Bind the root diagnostic to the installed CPSAT Lab API without solving."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import create_autospec, patch

from ortools.sat import cp_model_pb2

import anchor_service
from cpsat_lab import compare_models


def main():
    model = cp_model_pb2.CpModelProto()
    model.variables.add(name="c22", domain=[0, 882])
    profile = create_autospec(compare_models, return_value=SimpleNamespace(report={}))
    with TemporaryDirectory() as folder:
        source = Path(folder) / "source.pb"
        source.touch()
        with (
            patch("sys.argv", ["anchor_service", str(source), str(source), "--root"]),
            patch.object(anchor_service, "build", return_value=(model, 0, {0: 4}, {})),
            patch("cpsat_lab.compare_models", profile),
            redirect_stdout(StringIO()),
        ):
            anchor_service.main()
    assert profile.call_args.kwargs["fix"] == {"service_c22_ge_4": 1}
    assert profile.call_args.kwargs["upper"] == {"makespan": 882}


if __name__ == "__main__":
    main()
