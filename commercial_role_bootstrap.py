"""Retired entry point: never set permanent Neon passwords using SQL.

Neon may expose plaintext SQL password changes in query statistics.
Reset the restricted role through the Neon Console/API instead, then use
the reviewed local Stage 4 workflow and commercial_preflight.py.
This legacy command intentionally does not import a database driver,
ask for a password, connect to a server, or perform a mutation.
"""


def main():
    print("BLOCKED: old role bootstrap retired. Reset password in Neon Console; use Stage 4 and commercial_preflight.py.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
