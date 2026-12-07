"""Run an ordinary study driver with optional late address CSE."""

from pathlib import Path
import runpy
import sys

import kernel_build_args


def main():
    mode, driver, *args = sys.argv[1:]
    if mode not in ("original", "reuse"):
        raise ValueError("expected original or reuse")
    ordinary = kernel_build_args.build_kernel_with_args

    def compile_kernel(**options):
        if mode == "reuse":
            options["transform"] = [*options["transform"], "address-cse"]
        return ordinary(**options)

    kernel_build_args.build_kernel_with_args = compile_kernel
    sys.argv = [driver, *args]
    sys.path.insert(0, str(Path(driver).resolve().parent))
    runpy.run_path(driver, run_name="__main__")


if __name__ == "__main__":
    main()
