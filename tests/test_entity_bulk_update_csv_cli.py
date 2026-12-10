"""Tests for GUID-based entity bulk updates from CSV."""

import json
import os
import sys
from unittest.mock import patch

import pytest
from click.testing import CliRunner

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from purviewcli.cli.cli import main
from purviewcli.client._entity import Entity


@pytest.mark.parametrize(
    "response",
    [
        {"mutatedEntities": {"UPDATE": [{"guid": "table-guid"}]}},
        {"status": "error", "message": "Request timed out after 60 seconds"},
    ],
)
def test_entity_create_bulk_dispatches_once_and_preserves_response(response):
    payload = {
        "entities": [
            {
                "guid": "table-guid",
                "typeName": "DataSet",
                "attributes": {"description": "Updated description"},
            }
        ]
    }

    with patch("purviewcli.client.endpoint.get_data", return_value=response) as dispatch:
        result = Entity().entityCreateBulk({"--payloadFile": payload})

    dispatch.assert_called_once()
    request = dispatch.call_args.args[0]
    assert request["method"] == "POST"
    assert request["payload"] == payload
    assert result is response


def test_bulk_update_csv_sends_one_request_per_description_batch():
    runner = CliRunner()
    csv_content = "typeName,guid,description\n" + "".join(
        f"{'mssql_table' if i % 2 == 0 else 'mssql_column'},guid-{i},Description {i}\n"
        for i in range(601)
    )
    with runner.isolated_filesystem():
        with open("update.csv", "w", encoding="utf-8", newline="") as csv_file:
            csv_file.write(csv_content)

        with patch(
            "purviewcli.client.endpoint.get_data", return_value={"mutatedEntities": {}}
        ) as dispatch:
            result = runner.invoke(
                main,
                (
                    "entity",
                    "bulk-update-csv",
                    "--batch-size",
                    "300",
                    "--csv-file",
                    "update.csv",
                ),
                catch_exceptions=False,
            )

    assert result.exit_code == 0, result.output
    assert dispatch.call_count == 3
    batches = [call.args[0]["payload"]["entities"] for call in dispatch.call_args_list]
    assert [len(batch) for batch in batches] == [300, 300, 1]
    entities = [entity for batch in batches for entity in batch]
    assert [entity["guid"] for entity in entities] == [f"guid-{i}" for i in range(601)]
    assert [entity["attributes"] for entity in entities] == [
        {"description": f"Description {i}"} for i in range(601)
    ]


def test_bulk_update_csv_prefers_guid_and_maps_classification():
    csv_content = (
        "typeName,guid,qualifiedName,name,userDescription,classification\n"
        '"DataSet","5b80b2ea-db05-4404-b964-50f6f6f60000",'
        '"mssql://server/database/schema/table","table",'
        '"Updated description","Sensible"\n'
    )

    with CliRunner().isolated_filesystem():
        with open("update.csv", "w", encoding="utf-8", newline="") as csv_file:
            csv_file.write(csv_content)

        captured_update_payloads = []
        captured_classification_payloads = []

        def capture_update_call(args):
            with open(args["--payloadFile"], encoding="utf-8") as payload_file:
                captured_update_payloads.append(json.load(payload_file))
            return {"mutatedEntities": {}}

        def capture_classification_call(args):
            captured_classification_payloads.append(args)
            return {"guid": args["--guid"][0]}

        with (
            patch(
                "purviewcli.client._entity.Entity.entityCreateBulk",
                side_effect=capture_update_call,
            ),
            patch(
                "purviewcli.client._entity.Entity.entityCreateClassifications",
                side_effect=capture_classification_call,
            ),
        ):
            result = CliRunner().invoke(
                main,
                ("entity", "bulk-update-csv", "--csv-file", "update.csv"),
                catch_exceptions=False,
            )

    assert result.exit_code == 0, result.output
    assert captured_update_payloads == [
        {
            "entities": [
                {
                    "guid": "5b80b2ea-db05-4404-b964-50f6f6f60000",
                    "typeName": "DataSet",
                    "attributes": {
                        "name": "table",
                        "qualifiedName": "mssql://server/database/schema/table",
                        "userDescription": "Updated description",
                    },
                    "classifications": [{"typeName": "Sensible"}],
                }
            ]
        }
    ]
    assert captured_classification_payloads == [
        {
            "--guid": ["5b80b2ea-db05-4404-b964-50f6f6f60000"],
            "--payloadFile": [{"typeName": "Sensible"}],
        }
    ]


def test_bulk_update_csv_handles_classifications_plural_and_json_array():
    csv_content = (
        "typeName,guid,qualifiedName,name,userDescription,classifications\n"
        '"DataSet","5b80b2ea-db05-4404-b964-50f6f6f60000","mssql://server/db/schema/tab1","tab1","desc1","[""Sensible""]"\n'
        '"mssql_column","5b80b2ea-db05-4404-b964-50f6f6f60001","mssql://server/db/schema/tab2#col","col","desc2","Sensible"\n'
    )

    with CliRunner().isolated_filesystem():
        with open("update.csv", "w", encoding="utf-8", newline="") as csv_file:
            csv_file.write(csv_content)

        captured_update_payloads = []
        captured_classification_payloads = []

        def capture_update_call(args):
            with open(args["--payloadFile"], encoding="utf-8") as payload_file:
                captured_update_payloads.append(json.load(payload_file))
            return {"mutatedEntities": {}}

        def capture_classification_call(args):
            captured_classification_payloads.append(args)
            return {"guid": args["--guid"][0]}

        with (
            patch(
                "purviewcli.client._entity.Entity.entityCreateBulk",
                side_effect=capture_update_call,
            ),
            patch(
                "purviewcli.client._entity.Entity.entityCreateClassifications",
                side_effect=capture_classification_call,
            ),
        ):
            result = CliRunner().invoke(
                main,
                ("entity", "bulk-update-csv", "--csv-file", "update.csv"),
                catch_exceptions=False,
            )

    assert result.exit_code == 0, result.output
    assert captured_update_payloads == [
        {
            "entities": [
                {
                    "guid": "5b80b2ea-db05-4404-b964-50f6f6f60000",
                    "typeName": "DataSet",
                    "attributes": {
                        "name": "tab1",
                        "qualifiedName": "mssql://server/db/schema/tab1",
                        "userDescription": "desc1",
                    },
                    "classifications": [{"typeName": "Sensible"}],
                },
                {
                    "guid": "5b80b2ea-db05-4404-b964-50f6f6f60001",
                    "typeName": "DataSet",
                    "attributes": {
                        "name": "col",
                        "qualifiedName": "mssql://server/db/schema/tab2#col",
                        "userDescription": "desc2",
                    },
                    "classifications": [{"typeName": "Sensible"}],
                },
            ]
        }
    ]
    assert captured_classification_payloads == [
        {
            "--guid": ["5b80b2ea-db05-4404-b964-50f6f6f60000"],
            "--payloadFile": [{"typeName": "Sensible"}],
        },
        {
            "--guid": ["5b80b2ea-db05-4404-b964-50f6f6f60001"],
            "--payloadFile": [{"typeName": "Sensible"}],
        },
    ]
