"""`gwf builder ...`: gwf-builder as a gwf subcommand, next to `gwf run` and `gwf status`."""

import click

from .cli import main


@click.command(add_help_option=False, context_settings={"ignore_unknown_options": True})
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
@click.pass_context
def builder(ctx, args):
    """Edit the workflow in the browser, or view it as a live graph or a PDF.

    Run `gwf builder --help` for the subcommands (edit, view, pdf).
    """
    # The workflow file is the one gwf found, so `gwf -f other.py builder edit` works too.
    main(list(args), prog="gwf builder", workflow=str(ctx.obj.workflow_file), backend=ctx.obj.backend)
