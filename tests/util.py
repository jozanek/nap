import subprocess


def git(folder, *args):
    """Run git in FOLDER with a test user. Return its output."""
    r = subprocess.run(["git", "-C", folder, "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.strip()


def warnings_in(lines):
    """The lines that a `log` function got and that start with "warning:"."""
    return [line for line in lines if line.startswith("warning:")]


def read(path, mode="rb"):
    with open(path, mode) as f:
        return f.read()


def write(path, data, mode="wb"):
    with open(path, mode) as f:
        f.write(data)


def copy(src, dst):
    write(dst, read(src))
