#!/usr/bin/env python3
"""Migrate the WordPress site on the jaccoon.art server to a new domain.

The script logs in to the web server over SSH (ssh ubuntu@jaccoon.art) and
applies the domain migration steps documented on the MediaWiki page
http://jaccoon.art/mediawiki/index.php/WordPress:

1. Back up the WordPress database and the host configuration file.
2. Create /etc/wordpress/config-<new domain>.php for the new domain.
3. Replace the old domain with the new domain in wp_options and wp_posts.
4. Restart Apache.
5. Verify that http://<new domain>/wordpress answers with HTTP 200.

Usage:
    python update_wordpress_domain.py

Requirements:
    - OpenSSH client on PATH with key-based login to the server.
    - Passwordless sudo for the remote user (backup, config copy, restart).
"""

from __future__ import annotations

import datetime as dt
import re
import shlex
import subprocess
import sys
import time
import urllib.request

# Domain and server settings used for the migration.
OLD_DOMAIN = "jaccoon.art"
NEW_DOMAIN = "jaccoon.top"
SSH_TARGET = "ubuntu@jaccoon.art"
SITE_PATH = "/wordpress"

# Fixed paths of the Debian packaged WordPress installation.
CONFIG_DIR = "/etc/wordpress"
WP_CONFIG = "/usr/share/wordpress/wp-config.php"
BACKUP_ROOT = "~/website-backup"

# MySQL password shown on the command line is replaced by this mask in logs.
_SECRET_MASK = "MYSQL_PWD=***"


def run_remote(command: str, check: bool = True) -> subprocess.CompletedProcess:
    """Execute a shell command on the server through SSH."""
    # Hide database credentials from the printed command.
    printable = re.sub(r"MYSQL_PWD=\S+", _SECRET_MASK, command)
    print(f"\n$ {printable}")
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", SSH_TARGET, command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.stdout.strip():
        print(result.stdout.strip())
    if result.stderr.strip():
        print(result.stderr.strip())
    if check and result.returncode != 0:
        raise RuntimeError(f"Remote command failed (exit {result.returncode}): {printable}")
    return result


def read_settings() -> dict[str, str]:
    """Read database credentials and the table prefix from the current config."""
    host_config = f"{CONFIG_DIR}/config-{OLD_DOMAIN}.php"
    php_source = run_remote(f"sudo cat {shlex.quote(host_config)}").stdout

    settings: dict[str, str] = {}
    for key in ("DB_NAME", "DB_USER", "DB_PASSWORD", "DB_HOST"):
        match = re.search(rf"define\(\s*'{key}'\s*,\s*'([^']*)'\s*\)", php_source)
        if not match:
            raise RuntimeError(f"{key} was not found in {host_config}")
        settings[key] = match.group(1)

    # The table prefix defaults to wp_ but may be customized in wp-config.php.
    wp_source = run_remote(f"sudo cat {shlex.quote(WP_CONFIG)}").stdout
    match = re.search(r"\$table_prefix\s*=\s*'([^']+)'", wp_source)
    settings["TABLE_PREFIX"] = match.group(1) if match else "wp_"
    return settings


def mysql(settings: dict[str, str], sql: str) -> str:
    """Run a SQL statement with the WordPress database account."""
    command = (
        f"MYSQL_PWD={shlex.quote(settings['DB_PASSWORD'])} mysql "
        f"-u {shlex.quote(settings['DB_USER'])} "
        f"-h {shlex.quote(settings['DB_HOST'])} "
        f"-N -B {shlex.quote(settings['DB_NAME'])} -e {shlex.quote(sql)}"
    )
    return run_remote(command).stdout.strip()


def backup(settings: dict[str, str]) -> str:
    """Dump the database and copy the host config into a timestamped folder."""
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = f"{BACKUP_ROOT}/{stamp}"
    source_config = f"{CONFIG_DIR}/config-{OLD_DOMAIN}.php"

    run_remote(f"mkdir -p {backup_dir}")
    # --no-tablespaces avoids the PROCESS privilege error of the site account.
    run_remote(
        f"MYSQL_PWD={shlex.quote(settings['DB_PASSWORD'])} mysqldump "
        f"-u {shlex.quote(settings['DB_USER'])} "
        f"-h {shlex.quote(settings['DB_HOST'])} "
        f"--single-transaction --no-tablespaces {shlex.quote(settings['DB_NAME'])} "
        f"| gzip > {backup_dir}/wordpress.sql.gz"
    )
    # Keep a readable copy of the config file for rollback.
    run_remote(
        f"sudo cp -a {source_config} {backup_dir}/ && "
        f"sudo chown $(id -un):$(id -gn) {backup_dir}/config-{OLD_DOMAIN}.php"
    )
    run_remote(f"ls -lh {backup_dir}")
    return backup_dir


def create_host_config() -> None:
    """Add the host based config file required by the new domain."""
    # The Debian package selects /etc/wordpress/config-<host>.php by Host header,
    # so the existing file is copied instead of renamed to keep the old domain alive.
    # An existing file is kept because it may have been adjusted manually.
    run_remote(
        f"[ -e {CONFIG_DIR}/config-{NEW_DOMAIN}.php ] || "
        f"sudo cp -a {CONFIG_DIR}/config-{OLD_DOMAIN}.php "
        f"{CONFIG_DIR}/config-{NEW_DOMAIN}.php"
    )
    run_remote(f"sudo ls -l {CONFIG_DIR}")


def count_domain_rows(settings: dict[str, str], table: str, column: str) -> int:
    """Count rows that still contain the old domain in one column."""
    sql = (
        f"SELECT COUNT(*) FROM {table} "
        f"WHERE {column} LIKE '%{OLD_DOMAIN}%'"
    )
    return int(mysql(settings, sql) or 0)


def update_database(settings: dict[str, str]) -> None:
    """Replace the old domain with the new domain in the WordPress tables."""
    prefix = settings["TABLE_PREFIX"]
    targets = [
        (f"{prefix}options", "option_value"),
        (f"{prefix}posts", "post_content"),
        (f"{prefix}posts", "guid"),
    ]

    for table, column in targets:
        before = count_domain_rows(settings, table, column)
        print(f"\n[{table}.{column}] rows containing {OLD_DOMAIN}: {before}")
        mysql(
            settings,
            f"UPDATE `{table}` SET `{column}` = REPLACE(`{column}`, "
            f"'{OLD_DOMAIN}', '{NEW_DOMAIN}') "
            f"WHERE `{column}` LIKE '%{OLD_DOMAIN}%'",
        )
        after = count_domain_rows(settings, table, column)
        print(f"[{table}.{column}] rows containing {OLD_DOMAIN} after update: {after}")

    # Show the canonical site URLs to confirm the new domain took effect.
    print("\nCurrent site URLs:")
    mysql(
        settings,
        f"SELECT option_name, option_value FROM `{prefix}options` "
        f"WHERE option_name IN ('siteurl', 'home')",
    )


def restart_apache() -> None:
    """Restart Apache and confirm that it is running."""
    run_remote("sudo systemctl restart apache2")
    run_remote("systemctl is-active apache2")


def verify_remote() -> bool:
    """Request the site from the server itself with the new Host header."""
    command = (
        "curl -s -o /dev/null -w '%{http_code}' --max-time 10 "
        f"-H 'Host: {NEW_DOMAIN}' http://127.0.0.1{SITE_PATH}/"
    )
    status = run_remote(command, check=False).stdout.strip()
    print(f"\n{OLD_DOMAIN} server -> http://{NEW_DOMAIN}{SITE_PATH}/ : HTTP {status}")
    return status == "200"


def verify_local(retries: int = 5, delay: int = 5) -> bool:
    """Request the site from this machine to check the public entry point.

    Apache restarts and WordPress maintenance mode can answer 503 for a short
    moment, so the check is retried a few times before it is reported as failed.
    """
    url = f"http://{NEW_DOMAIN}{SITE_PATH}/"
    # Bypass any system proxy so the request reaches the server directly.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(1, retries + 1):
        try:
            with opener.open(url, timeout=20) as response:
                body = response.read(4096).decode("utf-8", errors="replace")
                print(f"Local -> {url} : HTTP {response.status} (attempt {attempt})")
                if response.status == 200 and NEW_DOMAIN in body:
                    return True
        except Exception as error:  # noqa: BLE001 - report any network failure
            print(f"Local -> {url} failed (attempt {attempt}): {error}")
        if attempt < retries:
            time.sleep(delay)
    return False


def main() -> int:
    print(f"WordPress domain migration: {OLD_DOMAIN} -> {NEW_DOMAIN}")
    print(f"SSH target: {SSH_TARGET}")

    settings = read_settings()
    backup_dir = backup(settings)
    create_host_config()
    update_database(settings)
    restart_apache()

    remote_ok = verify_remote()
    local_ok = verify_local()

    print("\nResult")
    print(f"  backup directory : {backup_dir}")
    print(f"  server check     : {'PASS' if remote_ok else 'FAIL'}")
    print(f"  public check     : {'PASS' if local_ok else 'FAIL'}")
    if not remote_ok:
        print("\nThe site did not answer 200 on the new domain. Roll back with:")
        print(f"  sudo cp -a {backup_dir}/config-{OLD_DOMAIN}.php {CONFIG_DIR}/")
        print(f"  gunzip -c {backup_dir}/wordpress.sql.gz | mysql -u <user> -p <db>")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
