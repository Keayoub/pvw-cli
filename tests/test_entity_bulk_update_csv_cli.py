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


@pytest.mark.parametrize(
    ("identifier", "description_column"),
    [("guid", "description"), ("guid", "Description"), ("qualifiedName", "description")],
)
def test_bulk_update_csv_empty_marker_clears_attributes_but_not_blank_cells(
    tmp_path, identifier, description_column
):
    csv_file = tmp_path / "update.csv"
    csv_file.write_text(
        f"typeName,{identifier},{description_column},userDescription,displayName\n"
        "DataSet,item-1,__EMPTY__,__EMPTY__,Keep name\n"
        'DataSet,item-2,"__EMPTY__",Keep user description,Keep name\n'
        "DataSet,item-3,,Keep user description,Keep name\n"
        'DataSet,item-4,"",Keep user description,Keep name\n'
        "DataSet,item-5,Prefix __EMPTY__ suffix,Keep user description,Keep name\n"
        "DataSet,item-6, __EMPTY__ ,Keep user description,Keep name\n",
        encoding="utf-8",
    )

    with patch(
        "purviewcli.client.endpoint.get_data", return_value={"mutatedEntities": {}}
    ) as dispatch:
        result = CliRunner().invoke(
            main,
            ("entity", "bulk-update-csv", "--csv-file", str(csv_file)),
            catch_exceptions=False,
        )

    assert result.exit_code == 0, result.output
    dispatch.assert_called_once()
    entities = dispatch.call_args.args[0]["payload"]["entities"]
    expected_descriptions = ["", "", None, None, "Prefix __EMPTY__ suffix", " __EMPTY__ "]
    for index, (entity, description) in enumerate(zip(entities, expected_descriptions), start=1):
        expected_attributes = {
            "userDescription": "" if index == 1 else "Keep user description",
            "displayName": "Keep name",
        }
        if description is not None:
            expected_attributes["description"] = description
        if identifier == "qualifiedName":
            expected_attributes["qualifiedName"] = f"item-{index}"
        else:
            assert entity["guid"] == f"item-{index}"
        assert entity["attributes"] == expected_attributes
    assert len(entities) == len(expected_descriptions)


def test_bulk_update_csv_empty_marker_in_attr_value(tmp_path):
    csv_file = tmp_path / "update.csv"
    csv_file.write_text(
        "typeName,guid,attrName,attrValue\n"
        "DataSet,item-1,description,__EMPTY__\n"
        "DataSet,item-2,userDescription,__EMPTY__\n"
        "DataSet,item-3,description,Keep description\n",
        encoding="utf-8",
    )

    with patch(
        "purviewcli.client.endpoint.get_data", return_value={"mutatedEntities": {}}
    ) as dispatch:
        result = CliRunner().invoke(
            main,
            ("entity", "bulk-update-csv", "--csv-file", str(csv_file)),
            catch_exceptions=False,
        )

    assert result.exit_code == 0, result.output
    dispatch.assert_called_once()
    entities = dispatch.call_args.args[0]["payload"]["entities"]
    assert [entity["attributes"] for entity in entities] == [
        {"description": ""},
        {"userDescription": ""},
        {"description": "Keep description"},
    ]


@pytest.mark.parametrize("identifier", ["guid", "qualifiedName"])
def test_bulk_update_csv_preserves_empty_marker_in_error_csv_for_retry(tmp_path, identifier):
    csv_file = tmp_path / "update.csv"
    csv_content = f"typeName,{identifier},description\nDataSet,item-1,__EMPTY__\n"
    csv_file.write_text(csv_content, encoding="utf-8")
    error_csv = tmp_path / "failed.csv"

    with patch(
        "purviewcli.client.endpoint.get_data",
        return_value={"status": "error", "message": "Request failed"},
    ):
        result = CliRunner().invoke(
            main,
            (
                "entity",
                "bulk-update-csv",
                "--csv-file",
                str(csv_file),
                "--error-csv",
                str(error_csv),
            ),
            catch_exceptions=False,
        )

    assert result.exit_code == 0, result.output
    assert error_csv.read_text(encoding="utf-8") == csv_content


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
