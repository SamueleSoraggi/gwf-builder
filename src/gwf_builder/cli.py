import argparse

from . import __version__, server


def main(argv=None, prog="gwf builder", workflow="workflow.py", backend=None):
    p = argparse.ArgumentParser(prog=prog, description="Build and visualize gwf workflows.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("edit", help="open the target editor in the browser")
    e.add_argument("workflow", nargs="?", default=workflow)
    e.add_argument("--port", type=int, default=8765)
    e.add_argument("--no-browser", action="store_true", help="do not open a browser (e.g. on a cluster)")

    v = sub.add_parser("view", help="live graph of any gwf workflow file, refreshed when the file changes")
    v.add_argument("workflow", nargs="?", default=workflow)
    v.add_argument("--port", type=int, default=8766)
    v.add_argument("--no-browser", action="store_true")
    v.add_argument("--expand", action="store_true", help="one node per job instead of per target")

    d = sub.add_parser("pdf", help="write the workflow graph as a PDF")
    d.add_argument("workflow", nargs="?", default=workflow)
    d.add_argument("-o", "--output", help="default: <workflow>.pdf")
    d.add_argument("--expand", action="store_true", help="one node per job instead of per target")

    a = p.parse_args(argv)
    if a.cmd == "edit":
        server.edit(a.workflow, a.port, not a.no_browser, backend)
    elif a.cmd == "view":
        server.view(a.workflow, a.port, not a.no_browser, collapse=not a.expand)
    else:
        print(f"Wrote {server.pdf(a.workflow, a.output, collapse=not a.expand)}")


if __name__ == "__main__":
    main()
