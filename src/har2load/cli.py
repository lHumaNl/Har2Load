"""Dependency-free CLI. JSON on stdout; opt-in, value-free logs on stderr."""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Never

from har2load import __version__
from har2load.application import Application, error_response
from har2load.domain import Har2LoadError, JSONValue


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        # argparse messages can echo paths, credentials and arbitrary input tokens.
        raise Har2LoadError("CLI_ARGUMENT_ERROR", "Invalid arguments; consult --help.")


def parser() -> argparse.ArgumentParser:
    root = SafeArgumentParser(
        description="Offline HAR import and bounded inspection (early alpha)."
    )
    root.add_argument("--version", action="version", version=f"Har2Load {__version__}")
    root.add_argument("--verbose", action="store_true", help="Value-free progress logs to stderr")
    commands = root.add_subparsers(dest="operation", required=True)
    select = commands.add_parser("select", help="Derive an explicit private load copy")
    har = select.add_subparsers(dest="format", required=True).add_parser(
        "har", help="Select source entries by pinned zero-based ranges")
    har.add_argument("source", type=Path)
    har.add_argument("--plan", type=Path, required=True)
    selection = har.add_mutually_exclusive_group(required=True)
    selection.add_argument("--check", action="store_true", help="Render and hash without writes")
    selection.add_argument("--output", type=Path, help="New directory for selected.har and map")
    review = commands.add_parser("review", help="Review generated offline evidence")
    exch = review.add_subparsers(dest="view", required=True).add_parser(
        "exchanges", help="Reconcile a pinned generated JMeter bundle against its workspace")
    exch.add_argument("--workspace", type=Path, required=True)
    exch.add_argument("--bundle", type=Path, required=True)
    exch.add_argument("--source", type=Path, help="Original HAR for a directly selected capture")
    exch.add_argument("--selection", type=Path, help="Matching selection output directory")
    exch.add_argument("--offset", type=int, default=0)
    exch.add_argument("--limit", type=int, default=10, help="Maximum rows per page (1..20)")
    exch.add_argument("--review-pin", help="Identity of bundle and optional map for continuation")
    jmx = commands.add_parser("jmx", help="Inspect a local donor or transfer one approved fragment")
    views = jmx.add_subparsers(dest="action", required=True)
    tree = views.add_parser("tree", help="Page through the private component hierarchy")
    tree.add_argument("donor", type=Path)
    tree.add_argument("--offset", type=int, default=0)
    tree.add_argument("--limit", type=int, default=20)
    tree.add_argument("--donor-sha256", help="Required for a continuation")
    node = views.add_parser("inspect", help="Read one private donor component's XML properties")
    node.add_argument("donor", type=Path)
    node.add_argument("--node", required=True, help="Component ID from jmx tree")
    node.add_argument("--donor-sha256", required=True)
    node.add_argument("--offset", type=int, default=0)
    node.add_argument("--limit", type=int, default=4096)
    deps = views.add_parser("dependencies", help="Inspect selected TF dependencies without loading")
    deps.add_argument("donor", type=Path)
    deps.add_argument("--fragment", required=True, help="Positional node ID from jmx tree")
    deps.add_argument("--donor-sha256", required=True)
    deps.add_argument("--offset", type=int, help="Read a bounded JSON-text fragment instead")
    transfer = views.add_parser("transfer", help="Derive a private JMX from a pinned transfer plan")
    transfer.add_argument("--workspace", type=Path, required=True)
    transfer.add_argument("--donor", type=Path, required=True)
    transfer.add_argument("--plan", type=Path, required=True)
    destination = transfer.add_mutually_exclusive_group(required=True)
    destination.add_argument("--check", action="store_true", help="Preview without writes")
    destination.add_argument("--output", type=Path, help="Publish into a new private directory")
    convert = commands.add_parser("convert", help="Inspect or derive a private protocol view")
    http1 = convert.add_subparsers(dest="format", required=True).add_parser(
        "http1", help="Check HTTP/2 versions and pseudo-headers; derive a new HTTP/1.1 HAR")
    http1.add_argument("source", type=Path)
    converted = http1.add_mutually_exclusive_group(required=True)
    converted.add_argument("--check", action="store_true", help="Inspect without writes")
    converted.add_argument("--output", type=Path, help="Publish a complete new HAR")
    exporting = commands.add_parser("export", help="Export a private offline review copy")
    saz = exporting.add_subparsers(dest="format", required=True).add_parser(
        "saz", help="Create a decoded, step-coloured Fiddler Classic archive")
    saz.add_argument("source", type=Path, help="HAR with optional entry comments")
    saz.add_argument("--reconstruct-forms", action="store_true",
                     help="Mark and reconstruct params-only URL-encoded POSTs for review")
    saz.add_argument("--capture-review", action="store_true",
                     help="Keep incomplete HTTP/1.x sessions with indexed review diagnostics")
    dest = saz.add_mutually_exclusive_group(required=True)
    dest.add_argument("--check", action="store_true", help="Render and hash without writes")
    dest.add_argument("--output", type=Path, help="New private SAZ archive")
    annotating = commands.add_parser("annotate", help="Label steps in a new full HAR; no filtering")
    annotating.add_argument("source", type=Path)
    annotating.add_argument("--steps", required=True, type=Path, help="Digest-pinned JSON step map")
    publish = annotating.add_mutually_exclusive_group(required=True)
    publish.add_argument("--check", action="store_true", help="Validate and render without writes")
    publish.add_argument("--output", type=Path, help="New private HAR file")
    importing = commands.add_parser(
        "import", help="Create a new private workspace; never overwrite"
    )
    importing.add_argument("source", type=Path, help="UTF-8 HAR file (up to 64 MiB)")
    importing.add_argument("--workspace", required=True, type=Path, help="New directory")
    importing.add_argument("--step-gap-seconds", type=float, default=5.0)
    summary = commands.add_parser("summary", help="Page through entry metadata (no URLs or bodies)")
    summary.add_argument("--workspace", required=True, type=Path)
    summary.add_argument("--offset", type=int, default=0)
    summary.add_argument("--limit", type=int, default=20, help="1 to 100 entries")
    summary.add_argument("--revision", type=int, help="Read an immutable historical revision")
    inspect = commands.add_parser("inspect", help="Read an explicit, unredacted bounded fragment")
    inspect.add_argument("--workspace", required=True, type=Path)
    inspect.add_argument("--exchange", help="Stable exchange ID from summary")
    inspect.add_argument("--section", default="entry", choices=[
        "entry", "request", "response", "request-body", "response-body", "groups", "diagnostics",
        "scenario", "history", "conflicts",
        "parameters", "variables", "extractors", "bindings", "extraction-checks",
        "validation-diagnostics", "analysis", "candidates", "analysis-diagnostics",
        "target-extensions", "code-blocks", "helpers", "extension-plan",
        "materialized-requests", "generation-diagnostics", "runtime-plan", "host-plan",
        "correlation-rules", "redirects", "jmeter-layout",
    ])
    inspect.add_argument("--pointer", default="", help="RFC 6901 pointer relative to selected JSON")
    inspect.add_argument("--offset", type=int, default=0, help="Character offset, not byte offset")
    inspect.add_argument("--limit", type=int, default=4096, help="1 to 4096 characters")
    inspect.add_argument("--revision", type=int, help="Read an immutable historical revision")
    changes = commands.add_parser(
        "changes", help="Validate/apply a typed changeset or inspect history"
    )
    actions = changes.add_subparsers(dest="action", required=True)
    for verb in ("validate", "apply"):
        action = actions.add_parser(verb)
        action.add_argument("changeset", type=Path, help="Strict JSON changeset, up to 1 MiB")
        action.add_argument("--workspace", required=True, type=Path)
    history = actions.add_parser("history", help="Page through committed change metadata")
    history.add_argument("--workspace", required=True, type=Path)
    history.add_argument("--offset", type=int, default=0)
    history.add_argument("--limit", type=int, default=20)
    history.add_argument("--revision", type=int)
    validate = commands.add_parser(
        "validate", help="Check model contracts and recorded extractions"
    )
    validate.add_argument("--workspace", required=True, type=Path)
    validate.add_argument("--offset", type=int, default=0)
    validate.add_argument("--limit", type=int, default=20)
    validate.add_argument("--revision", type=int)
    analyze = commands.add_parser(
        "analyze", help="Discover bounded candidates without applying edits"
    )
    analyze.add_argument("--workspace", required=True, type=Path)
    analyze.add_argument("--offset", type=int, default=0)
    analyze.add_argument("--limit", type=int, default=20)
    analyze.add_argument("--revision", type=int)
    for command in (analyze, inspect):
        command.add_argument("--correlation-rules", type=Path, metavar="FILE",
                             help="Offline, explicit correlation rules; never applied to the model")
        command.add_argument("--rules-sha256", help="Pin rule bytes for a continuation")
    report = commands.add_parser(
        "report", help="Read/export a private revision-pinned evidence report"
    )
    report.add_argument("--workspace", required=True, type=Path)
    report.add_argument("--revision", type=int)
    report.add_argument("--compare-revision", type=int)
    report.add_argument("--format", choices=("json", "markdown"), default="json")
    report.add_argument("--offset", type=int, default=0)
    report.add_argument("--limit", type=int, default=4096)
    report.add_argument(
        "--output", type=Path, help="New directory for JSON/Markdown pair and manifest"
    )
    generate = commands.add_parser(
        "generate", help="Prepare supported artifacts; never execute targets"
    )
    generate.add_argument("--workspace", required=True, type=Path)
    generate.add_argument("--revision", type=int)
    generate.add_argument("--target", choices=("both", "jmeter", "loadrunner"), default="both")
    generate.add_argument("--jmeter-json-extractor", choices=("strict", "native"),
                          help="Direct main-sample JSONPath for eligible ordinary JMeter exports "
                               "(default); strict retains guarded scalar validation")
    generate.add_argument("--sampler-label-query", action="store_true",
                          help="Include readable URL query fields in private JMeter labels")
    generate.add_argument("--jmeter-arguments", choices=("auto", "editable", "raw"), default="auto",
                          help="JMeter parameter table: lossless where possible (auto), allow "
                               "ordinary form normalization (editable), or preserve raw fields")
    generate.add_argument("--initial-cookie", action="append", default=[],
                          metavar="EXCHANGE_ID:/request/cookies/INDEX",
                          help="Seed one selected native cookie; repeatable; "
                          "/response/cookies/INDEX also supported. Default: empty jar, "
                          "normal scenario authentication.")
    destination = generate.add_mutually_exclusive_group(required=True)
    destination.add_argument("--check", action="store_true", help="Render/check without writing")
    destination.add_argument("--output", type=Path, help="New private output directory")
    compose = commands.add_parser("compose", help="Prepare a new independent-UC JMeter plan")
    compose_jmx = compose.add_subparsers(dest="target", required=True).add_parser("jmeter")
    compose_jmx.add_argument("--uc", nargs=2, action="append", required=True,
                             metavar=("TF_LABEL", "GENERATION_DIRECTORY"),
                             help="Use one generated JMeter bundle; specify 2 to 16 labeled UCs")
    compose_jmx.add_argument("--shared-steps", action="append", type=Path, metavar="FILE",
                             help="Explicit pinned plan of shared step groups; default: no reuse")
    generate.add_argument("--host-layout", choices=("auto", "defaults", "literal"),
                          help="Use a historical host layout instead of grouped UDV")
    generate.add_argument("--udv-config", "--service-aliases", type=Path, metavar="FILE",
                          help="Optional JSON: name services and group generated variables")
    compose_jmx.add_argument("--host-layout", choices=("auto", "defaults", "literal"),
                             default="auto", help="JMeter domain layout (default: auto)")
    output = compose_jmx.add_mutually_exclusive_group(required=True)
    output.add_argument("--check", action="store_true", help="Validate and render without writes")
    output.add_argument("--output", type=Path, help="New private composition directory")
    return root


def main(argv: list[str] | None = None) -> int:
    operation = "cli"
    exit_code = 0
    result: dict[str, JSONValue]
    try:
        args = parser().parse_args(argv)
        operation = args.operation
        if args.verbose:
            logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
        app = Application()
        if operation == "select":
            from har2load.har_selection import select_har

            operation = "select.har"
            result = select_har(args.source, args.plan, args.output)
        elif operation == "review":
            from har2load.exchange_review import review_exchanges

            operation = "review.exchanges"
            result = review_exchanges(app, args.workspace, args.bundle, source=args.source,
                                      selection=args.selection, offset=args.offset,
                                      limit=args.limit, review_pin=args.review_pin)
        elif operation == "jmx":
            from har2load.jmx_transfer import dependencies, node_view, transfer_fragment, tree_view

            operation = f"jmx.{args.action}"
            if args.action == "tree":
                result = tree_view(args.donor, args.donor_sha256, args.offset, args.limit)
            elif args.action == "inspect":
                result = node_view(args.donor, args.donor_sha256, args.node, args.offset,
                                   args.limit)
            elif args.action == "dependencies":
                result = dependencies(args.donor, args.donor_sha256, args.fragment, args.offset)
            else:
                result = transfer_fragment(app, args.workspace, args.donor, args.plan, args.output)
                if result["status"] == "error":
                    exit_code = 3
        elif operation == "convert":
            from har2load.http1_convert import convert_http1

            operation = "convert.http1"
            result = convert_http1(args.source, args.output)
            if result["status"] == "error":
                exit_code = 3
        elif operation == "export":
            from har2load.saz_export import export_saz

            operation = "export.saz"
            result = export_saz(args.source, args.output, reconstruct_forms=args.reconstruct_forms,
                                capture_review=args.capture_review)
        elif operation == "annotate":
            from har2load.annotation import annotate

            result = annotate(args.source, args.steps, args.output)
        elif operation == "import":
            result = app.import_capture(args.source, args.workspace, args.step_gap_seconds)
        elif operation == "summary":
            result = app.summary(args.workspace, args.offset, args.limit, args.revision)
        elif operation == "validate":
            result = app.validate(args.workspace, args.offset, args.limit, args.revision)
            if result["status"] == "error":
                exit_code = 3
        elif operation == "analyze":
            result = app.analyze(args.workspace, args.offset, args.limit, args.revision,
                                 correlation_rules=args.correlation_rules,
                                 rules_sha256=args.rules_sha256)
        elif operation == "report":
            result = app.report(
                args.workspace, format=args.format, offset=args.offset, limit=args.limit,
                revision=args.revision, compare_revision=args.compare_revision, output=args.output,
            )
        elif operation == "compose":
            from har2load.composition import compose_jmeter

            operation = "compose.jmeter"
            plans = args.shared_steps or []
            if len(plans) > 1:
                raise Har2LoadError("COMPOSE_SHARED_PLAN_INVALID", "Specify at most one plan.", 2)
            result = compose_jmeter([(label, Path(source)) for label, source in args.uc],
                                    output=args.output, shared_steps=plans[0] if plans else None,
                                    host_layout=args.host_layout)
        elif operation == "generate":
            result = app.generate(
                args.workspace, output=args.output, revision=args.revision,
                targets=("jmeter", "loadrunner") if args.target == "both" else (args.target,),
                initial_cookies=tuple(args.initial_cookie),
                host_layout=args.host_layout, include_query=args.sampler_label_query,
                argument_mode=args.jmeter_arguments, udv_config=args.udv_config,
                json_extractor=args.jmeter_json_extractor,
            )
            if result["status"] == "error":
                exit_code = 3
        elif operation == "changes":
            operation = f"changes.{args.action}"
            if args.action == "validate":
                result = app.changes_validate(args.workspace, args.changeset)
            elif args.action == "apply":
                result = app.changes_apply(args.workspace, args.changeset)
            else:
                result = app.changes_history(args.workspace, args.offset, args.limit, args.revision)
        else:
            result = app.inspect(
                args.workspace, args.exchange, section=args.section,
                pointer=args.pointer, offset=args.offset, limit=args.limit,
                revision=args.revision,
                correlation_rules=args.correlation_rules, rules_sha256=args.rules_sha256,
            )
    except Har2LoadError as error:
        result = error_response(operation, error)
        exit_code = error.exit_code
    except (OSError, ValueError, RecursionError, OverflowError):
        # Do not expose source fragments or path-bearing exception text.
        result = error_response(operation, Har2LoadError("INTERNAL_ERROR", "Operation failed.", 1))
        exit_code = 1
    output = json.dumps(result, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    if len(output.encode("utf-8")) > 65536:
        output = json.dumps(error_response(
            operation,
            Har2LoadError("OUTPUT_LIMIT", "Output exceeds limit; select a smaller view.", 2),
        ))
        exit_code = 2
    try:
        sys.stdout.write(output + "\n")
    except BrokenPipeError:
        return 5
    return exit_code
