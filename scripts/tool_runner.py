"""Small allowlist of observation commands, with replayable logs."""

from common import *


def run(a, w):
    cmd = a.command
    if cmd[:1] == ["--"]:
        cmd = cmd[1:]
    require(
        cmd and cmd[0] in "ls head tail cat wc sha256sum stat grep cut pwd".split(),
        "unsupported read tool",
    )
    require(not any(x in ("-f", "--follow") for x in cmd), "no follow")
    for i in range(min(3, max(a.retries, 0)) + 1):
        try:
            r = subprocess.run(
                cmd, capture_output=True, timeout=min(60, a.timeout), stdin=subprocess.DEVNULL
            )
            out, err, code = r.stdout, r.stderr, r.returncode
        except subprocess.TimeoutExpired as e:
            out, err, code = e.stdout or b"", b"timeout", 124
        if not code:
            break
    name = "tools/" + signature(cmd)[:12] + "-" + str(time.time_ns())
    write(w / (name + ".out"), out)
    write(w / (name + ".err"), err)
    return dict(
        command=cmd,
        path=name,
        stdout_sha256=digest(out),
        stderr_sha256=digest(err),
        attempts=i + 1,
        blocking_issues=[] if not code else [code],
    )


if __name__ == "__main__":
    sys.exit(cli("tool_runner", run))
