# Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0
"""Profile the API with: uv run --with yappi python profile_api.py."""

import os
from pathlib import Path

import yappi


def main():
    os.environ["SCOPE_API_RELOAD"] = "false"
    yappi.set_clock_type("wall")
    yappi.start(builtins=True, profile_threads=True)

    try:
        from scope.app import main as run_api

        run_api()
    finally:
        yappi.stop()
        stats = yappi.get_func_stats().sort("ttot")
        function_width = max((len(stat.name) for stat in stats), default=0)
        function_width = max(function_width, len("function"))
        project_prefix = str(Path(__file__).resolve().parent.parent) + os.sep
        with open("api-profile.txt", "w") as report:
            print(
                f"Clock type: {yappi.get_clock_type().upper()}\n"
                "Ordered by: totaltime, desc\n",
                file=report,
            )
            print(
                f"{'ncall':<12}  {'tsub':>12}  {'ttot':>12}  {'tavg':>12}  "
                f"{'function':<{function_width}}  name",
                file=report,
            )
            for stat in stats:
                calls = (
                    f"{stat.ncall}/{stat.nactualcall}"
                    if stat.is_recursive()
                    else str(stat.ncall)
                )
                print(
                    f"{calls:<12}  {stat.tsub:>12.6f}  {stat.ttot:>12.6f}  "
                    f"{stat.tavg:>12.6f}  {stat.name:<{function_width}}  "
                    f"{stat.full_name.removeprefix(project_prefix)}",
                    file=report,
                )
        print("Saved api-profile.txt")

        execute_module = Path(__file__).resolve().parent / "scope/connectors/neo4j.py"
        callers = [
            (stat, child)
            for stat in stats
            for child in stat.children
            if child.name == "Neo4JConnector.execute"
            and Path(child.module).resolve() == execute_module
        ]
        callers.sort(key=lambda pair: pair[1].ttot, reverse=True)
        with open("api-profile-neo4j-execute-callers.txt", "w") as report:
            print(
                f"Clock type: {yappi.get_clock_type().upper()}\n"
                "Direct callers of Neo4JConnector.execute; counts and times "
                "refer to calls to execute.\n",
                file=report,
            )
            print(
                f"{'ncall':<12}  {'tsub':>12}  {'ttot':>12}  {'tavg':>12}  "
                f"{'function':<{function_width}}  name",
                file=report,
            )
            for parent, child in callers:
                calls = (
                    f"{child.ncall}/{child.nactualcall}"
                    if child.is_recursive()
                    else str(child.ncall)
                )
                print(
                    f"{calls:<12}  {child.tsub:>12.6f}  {child.ttot:>12.6f}  "
                    f"{child.ttot / child.ncall:>12.6f}  "
                    f"{parent.name:<{function_width}}  "
                    f"{parent.full_name.removeprefix(project_prefix)}",
                    file=report,
                )
            if not callers:
                print("No calls to Neo4JConnector.execute were recorded.", file=report)
        print("Saved api-profile-neo4j-execute-callers.txt")


if __name__ == "__main__":
    main()
