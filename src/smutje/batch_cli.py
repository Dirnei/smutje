"""What kptncook's CLI cannot do: import favourites in parts. `backup-favorites` holds all of them
in memory at once, 350 MB for 578 recipes, and `sync-with-mealie` first reads every recipe in
Mealie, each time.

    python -m smutje.batch_cli favorite-ids          -> favorites.json, a list of KptnCook IDs
    python -m smutje.batch_cli save-recipes <id>...  -> kptncook.json, as kptncook writes it
    python -m smutje.batch_cli create-recipes        <- kptncook.json, creates them in Mealie

`create-recipes` does not look for duplicates: the caller has, by KptnCook ID.

Runs as its own process in a kptncook home, like the CLI, so its memory is free again after
each part. It uses kptncook's Python code, which may change with any version: that is pinned.
Errors read like the CLI's.
"""
import json
import os
import sys
from pathlib import Path

import httpx
from kptncook.api import KptnCookClient, _collect_recipe_identifiers
from kptncook.http_errors import UserFacingError, format_http_status_error, format_request_error
from kptncook.mealie import kptncook_to_mealie
from kptncook.services.repository import RepositoryServiceError, save_recipe_entries
from kptncook.services.workflows import (_describe_mealie_failure, get_mealie_client,
                                         load_kptncook_recipes_from_repository)


def create_recipes() -> None:
    failed = False
    client = get_mealie_client()
    try:
        for recipe in load_kptncook_recipes_from_repository().recipes:
            try:
                client.create_recipe(kptncook_to_mealie(recipe))
            except Exception as e:   # goes on with the others, like sync-with-mealie
                failed = True
                print(f"- recipe ({recipe.id.oid}): {_describe_mealie_failure(e)}", flush=True)
    finally:
        client.close()
    if failed:
        sys.exit(1)


def main(args: list[str]) -> None:
    command, *oids = args
    if command == "create-recipes":
        try:
            create_recipes()
        except UserFacingError as e:
            sys.exit(str(e))
        return
    action = "fetching favorites" if command == "favorite-ids" else "resolving recipes"
    try:
        client = KptnCookClient()
        try:
            if command == "favorite-ids":
                found = _collect_recipe_identifiers(client.list_favorites())
                (Path(os.environ["KPTNCOOK_HOME"]) / "favorites.json").write_text(
                    json.dumps([value for kind, value in found if kind == "oid"]), encoding="utf-8")
            else:
                save_recipe_entries(client.get_by_ids([("oid", oid) for oid in oids]))
        finally:
            client.close()
    except httpx.HTTPStatusError as e:
        sys.exit(format_http_status_error(e.response, action=action))
    except httpx.HTTPError as e:
        sys.exit(format_request_error(e))
    except (ValueError, RepositoryServiceError) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main(sys.argv[1:])
