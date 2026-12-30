"""CLI entry point for schema-to."""

import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Final, NamedTuple, Self

from typer import Argument, BadParameter, Exit, Option, Typer, echo

from schema_to.io.file import FileDataSink, FileDataSourceFactory, SchemaMapDirectorySource
from schema_to.io.media_type import MediaTypes
from schema_to.io.source import DataSource
from schema_to.pipeline import Pipeline
from schema_to.result import Err, Ok
from schema_to.transpile.std_router import SupportedTarget, TranspilerRouter

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

TEMPLATE_CONSUMER_KEYWORDS: Final[list[str]] = ["x-fastapi-template"]


class NamedTemplate(NamedTuple):
    name: str
    path: Path

    @classmethod
    def parse(cls, spec: str) -> Self:
        name, sep, path = spec.partition("=")
        if not sep or not name:
            msg = f"Invalid --template {spec}; expected NAME=PATH."
            raise ValueError(msg)
        return cls(name, Path(path))

    def __str__(self) -> str:
        return f"{self.name}={self.path}"


CWD: Final = Path.cwd()
cli = Typer(
    name="schema-to",
    help="Transpile JSON Schema 2020-12 and OpenAPI 3.1/3.2 into various code and documentation formats.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
ROUTER = TranspilerRouter()


@cli.command()
def transpile(
    paths: Annotated[list[Path], Argument(help="Input file and/or directory paths.")],
    *,
    recurse: Annotated[
        bool,
        Option("-r", "--recurse/--no-recurse", help="Search for input files in subdirectories."),
    ] = False,
    hidden: Annotated[bool, Option(help="Include hidden files when scanning directories.")] = False,
    output: Annotated[
        Path,
        Option(
            "-o",
            "--output",
            show_default=False,
            help="Output directory. [grey50]\\[default: .][/grey50]",
        ),
    ] = CWD,
    target: Annotated[
        SupportedTarget,
        Option(
            "-a",
            "--as",
            parser=SupportedTarget,
            metavar="<enum>",
            show_choices=False,
            help=f"Target format. Options: {', '.join(f'[bright_yellow]{f.value}[/bright_yellow]' for f in SupportedTarget)}.",
        ),
    ] = SupportedTarget.PASS_THRU,
    template: Annotated[
        list[NamedTemplate] | None,
        Option(
            parser=NamedTemplate.parse,
            metavar="<name=path>",
            help=f"Register a Jinja template for an extension keyword to reference."
            f" Referencing keywords: {', '.join(f'[grey69]{k}[/grey69]' for k in TEMPLATE_CONSUMER_KEYWORDS)}.",
        ),
    ] = None,
    yaml: Annotated[bool, Option("--yaml/--json", help="Emit YAML instead of JSON.")] = False,
    schema_map: Annotated[
        bool, Option("--map/--single", help="Parse each input file as a map of names to schemas.")
    ] = False,
    roots: Annotated[
        list[str] | None,
        Option(
            help="Only produce output artifacts for these named schema nodes."
            " Can be a `$defs` entry, a --map schema name, or an OpenAPI component name."
        ),
    ] = None,
) -> None:
    """Transpile one or more schema sources into the requested target formats."""
    output_media_type = MediaTypes.yaml if yaml else MediaTypes.json
    root_set = frozenset(roots) if roots else None
    templates = _load_templates(template or [])
    transpilers = ROUTER.route(
        target, output_media_type, templates=templates, roots=root_set, schema_map=schema_map
    )
    sources = _sources(paths, recursive=recurse, schema_map=schema_map, include_hidden=hidden)
    pipeline = Pipeline(sources=sources, transpilers=transpilers, sink=FileDataSink(output))
    match pipeline.process():
        case Ok(summary):
            echo(
                f"Wrote {summary.artifacts_written} artifact(s) from "
                f"{summary.docs_used} document(s)."
            )
            for w in summary.warnings:
                echo(f"warning: {w}", err=True)
        case Err(errors):
            for e in errors:
                echo(f"error: {e}", err=True)
            raise Exit(1)


def _sources(
    paths: Sequence[Path], *, recursive: bool, schema_map: bool, include_hidden: bool
) -> Sequence[DataSource]:
    """Build the data sources for the given paths.

    A schema map cannot be told from a single schema by file name,
    so the flag — not the extension — selects the source.
    """
    if not schema_map:
        return FileDataSourceFactory(recursive=recursive, include_hidden=include_hidden).get(paths)
    return [SchemaMapDirectorySource(path, recursive=recursive) for path in paths]


def _load_templates(templates: Sequence[NamedTemplate]) -> Mapping[str, str]:
    by_name = {name: set() for name, _ in templates}
    for t in templates:
        by_name[t.name].add(str(t))
    clashes = []
    for ts in by_name.values():
        if len(ts) > 1:
            clashes += ts
    if clashes:
        msg = f"Some templates share names: {', '.join(clashes)}"
        raise BadParameter(msg)
    return {name: Path(path).read_text(encoding="utf-8") for name, path in templates}


if __name__ == "__main__":
    cli()
