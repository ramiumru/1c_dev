"""Emit the CLI exit code for tools that only expose command output."""
import sys
import traceback


def run_cli(main):
    stdout, stderr = sys.stdout, sys.stderr
    try:
        code = main()
    except SystemExit as exc:
        code = exc.code
        if code is not None and not isinstance(code, int):
            print(code, file=stderr)
            code = 1
    except KeyboardInterrupt:
        print("Interrupted.", file=stderr)
        code = 130
    except Exception:
        traceback.print_exc(file=stderr)
        code = 1
    code = int(code or 0)
    stderr.flush()
    print(f"HARNESS_EXIT={code}", file=stdout, flush=True)
    raise SystemExit(code)
