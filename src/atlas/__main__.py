"""`python -m atlas <command>`: the CLI without the `atlas` launcher script."""

from atlas.cli import main

raise SystemExit(main())
