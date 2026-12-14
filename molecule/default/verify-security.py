"""Check base account and effective SSH policy without repairing it or disclosing secrets."""

import ipaddress
import pwd
import re
import socket
import subprocess
import sys
from pathlib import Path

MAX_PORT = 65535
PASSWORD_FIELD_COUNT = 2
POLICY = {
    "passwordauthentication": "no",
    "kbdinteractiveauthentication": "no",
    "permitrootlogin": "no",
    "pubkeyauthentication": "yes",
}


def check_accounts() -> None:
    """Require locked root/admin passwords without emitting shadow fields."""
    entries = [line.split(":") for line in Path("/etc/shadow").read_text().splitlines()]
    for user in ("root", "admin"):
        matches = [entry for entry in entries if entry[0] == user]
        if len(matches) != 1 or len(matches[0]) < PASSWORD_FIELD_COUNT or not matches[0][1].startswith(("!", "*")):
            message = "Base root/admin passwords must be locked"
            raise ValueError(message)
        pwd.getpwnam(user)


def check_baked_keys() -> None:
    """Reject even empty or dangling standard authorized-key files before injection."""
    for account in pwd.getpwall():
        for name in ("authorized_keys", "authorized_keys2"):
            path = Path(account.pw_dir) / ".ssh" / name
            if path.exists() or path.is_symlink():
                message = "Base image must not contain authorized-key files"
                raise ValueError(message)


def sshd_config(*args: str) -> dict[str, str]:
    """Capture daemon diagnostics privately, returning only parsed effective settings."""
    result = subprocess.run(  # noqa: S603 -- Fixed daemon executable and internally constructed arguments.
        ["/usr/sbin/sshd", *args], check=True, capture_output=True, text=True, timeout=30
    )
    return dict(line.split(None, 1) for line in result.stdout.splitlines() if " " in line)


class ListenerError(ValueError):
    """Report unsupported listener evidence without exposing process arguments."""


def check_listener() -> None:
    """Require the systemd listener to use the default executable and configuration."""
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", "--property=MainPID", "--value", "sshd.service"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    pid = result.stdout.strip()
    if not pid.isascii() or not pid.isdecimal() or int(pid) <= 0:
        message = "Cannot resolve sshd.service MainPID"
        raise ListenerError(message)
    process = Path("/proc") / pid
    if not (process / "exe").samefile("/usr/sbin/sshd"):
        message = "SSH listener executable differs from /usr/sbin/sshd"
        raise ListenerError(message)
    command = (process / "cmdline").read_bytes()
    # OpenSSH prepare_proctitle joins saved argv without quoting. Never shlex-split it:
    # only a complete known default title proves there were no -f/-o overrides.
    arguments = command.rstrip(b"\0").split(b"\0")
    default_argv = arguments == [b"/usr/sbin/sshd", b"-D"]
    default_title = re.fullmatch(
        rb"sshd: /usr/sbin/sshd -D \[listener\] [0-9]+ of [0-9]+-[0-9]+ startups",
        arguments[0],
    )
    if not command.endswith(b"\0") or not (default_argv or (len(arguments) == 1 and default_title)):
        message = "Unsupported SSH listener invocation; require /usr/sbin/sshd -D without overrides (including -f/-o)"
        raise ListenerError(message)


def check_ssh(connection: str) -> None:
    """Evaluate Match policy for both users with the guest-visible SSH connection tuple."""
    remote, remote_port, local, local_port = connection.split()
    ipaddress.ip_address(remote)
    ipaddress.ip_address(local)
    for port in (remote_port, local_port):
        if not port.isascii() or not port.isdecimal() or not 0 < int(port) <= MAX_PORT:
            message = "Invalid guest SSH connection"
            raise ValueError(message)
    check_listener()
    sshd_config("-t")
    host = remote
    if sshd_config("-T").get("usedns") == "yes":
        try:
            reverse = socket.gethostbyaddr(remote)[0]
            addresses = socket.getaddrinfo(reverse, None)
            if any(ipaddress.ip_address(address[4][0]) == ipaddress.ip_address(remote) for address in addresses):
                host = reverse.lower()
        except OSError:
            pass  # Match sshd's numeric-address fallback when reverse/forward resolution fails.
    for user in ("admin", "root"):
        context = f"user={user},addr={remote},host={host},laddr={local},lport={local_port}"
        config = sshd_config("-T", "-C", context)
        if any(config.get(key) != value for key, value in POLICY.items()):
            message = "Base effective SSH policy is insecure"
            raise ValueError(message)


def main() -> None:
    """Run offline pre-injection checks or runtime policy checks with nonrevealing failures."""
    try:
        (connection,) = sys.argv[1:]
        check_accounts()
        if connection == "--offline":
            check_baked_keys()
        else:
            check_ssh(connection)
    except ListenerError as error:
        sys.exit(str(error))
    except OSError, KeyError, ValueError, subprocess.SubprocessError:
        sys.exit("Base security validation failed; check account locks, baked keys and SSH policy")


if __name__ == "__main__":
    main()
