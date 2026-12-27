"""The parser of `cq git release`, apart from `release.py`: building the `cq git` parser imports
nothing a release runs."""
from __future__ import annotations


def add_parser(sub) -> None:
    sp = sub.add_parser("release", help="the stages of a release: where it stands, the changelog entry, the "
                                          "annotated tag and the provider's release")
    rel = sp.add_subparsers(dest="action", required=True)
    pp = rel.add_parser("draft", help="the ## <version> entry from ## Unreleased, the changelog.d fragments and the "
                                      "merges since the previous tag; --write puts it in CHANGELOG.md")
    pp.add_argument("release_version", metavar="X.Y.Z", help="the version the entry is for")
    pp.add_argument("--since", metavar="REF", help="the previous release (default: the last version tag before --to)")
    pp.add_argument("--to", metavar="REF", help="the tip to tag (default: HEAD)")
    pp.add_argument("--write", action="store_true", help="write the entry into CHANGELOG.md")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = rel.add_parser("tag", help="on the primary branch: commit CHANGELOG.md alone and create the "
                                    "annotated tag whose message is the entry; never pushes")
    pp.add_argument("release_version", metavar="X.Y.Z", help="the tag to create")
    pp.add_argument("--allow-missing-fragments", action="store_true",
                    help="tag although the entry carries neither a new changelog.d fragment nor its id")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = rel.add_parser("push", help="from the clean primary branch: push it and the version's annotated "
                                     "tag in one atomic push; a second run has nothing to push")
    pp.add_argument("release_version", metavar="X.Y.Z", help="the tag on HEAD")
    pp.add_argument("--remote", default="origin", metavar="NAME", help="default: origin")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = rel.add_parser("publish", help="after the tag is pushed: a GitHub Release with the entry, or "
                                        "on Azure DevOps the tag's link")
    pp.add_argument("release_version", metavar="X.Y.Z", help="the pushed tag")
    pp.add_argument("--remote", default="origin", metavar="NAME", help="default: origin")
    pp.add_argument("--draft", action="store_true", help="GitHub only: a draft release")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = rel.add_parser("status", help="the release's stages: which are on and why, the signal of each "
                                       "and the next one; writes nothing")
    pp.add_argument("--spec", metavar="ID", help="the conducting spec")
    pp.add_argument("--remote", default="origin", metavar="NAME", help="default: origin")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = rel.add_parser("proof", help="whether the CI already judged the content of a commit, and which "
                                      "workflow judged it more than once; writes nothing")
    pp.add_argument("--commit", metavar="REV", help="default: the last merge into the remote's primary")
    pp.add_argument("--remote", default="origin", metavar="NAME", help="default: origin")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
