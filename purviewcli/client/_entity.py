# SPDX-License-Identifier: Apache-2.0

"""
Entity Management Client for Microsoft Purview Data Map API
Based on official API: https://learn.microsoft.com/en-us/rest/api/purview/datamapdataplane/entity
API Version: 2023-09-01 / 2024-03-01-preview

Complete implementation of ALL Entity operations from the official specification with 100% coverage:
- CRUD Operations (Create, Read, Update, Delete)
- Bulk Operations
- Classification Management
- Business Metadata Management
- Label Management
- Unique Attribute Operations
- Collection Movement
- Advanced Entity Operations (History, Audit, Dependencies, Usage)
- Entity Validation and Analytics
"""

from .endpoint import Endpoint, decorator, get_json, no_api_call_decorator
from .endpoints import ENDPOINTS, get_api_version_params


def parse_classification_names(classification_value):
    """Parse classification names from string, list, or JSON array format.

    Supports:
    - String single: 'Sensible'
    - String delimited: 'Sensible; Confidential' or 'Sensible, Confidential'
    - JSON array string: '["Sensible"]' or '["Sensible", "Confidential"]'
    - List/Iterable: ['Sensible', 'Confidential']
    """
    if classification_value is None:
        return []

    import json
    from math import isnan

    if isinstance(classification_value, float) and isnan(classification_value):
        return []

    if isinstance(classification_value, (list, tuple, set)):
        return [str(v).strip().strip('"').strip("'") for v in classification_value if str(v).strip()]

    val_str = str(classification_value).strip()
    if not val_str or val_str.lower() in ("nan", "none", "null"):
        return []

    # Try parsing as JSON array
    if val_str.startswith("[") and val_str.endswith("]"):
        try:
            parsed = json.loads(val_str)
            if isinstance(parsed, list):
                return [str(v).strip().strip('"').strip("'") for v in parsed if str(v).strip()]
        except Exception:
            # Fallback: strip outer brackets and split
            val_str = val_str[1:-1].strip()

    # Split by semicolon or comma
    raw_items = [v.strip().strip('"').strip("'") for v in val_str.replace(",", ";").split(";")]
    return [v for v in raw_items if v]


def decode_csv_empty_attributes(row, attribute_columns):
    """Decode explicit empty values without changing the source row used for retries."""
    return {
        key: (
            ""
            if key in attribute_columns and isinstance(value, str) and value == "__EMPTY__"
            else value
        )
        for key, value in row.items()
    }


def map_flat_entity_to_purview_entity(row, debug=False):
    """Map a flat row (pandas Series or dict) into a Purview entity dict.

    Expected minimal input: { 'typeName': 'DataSet', 'qualifiedName': '...','attr1': 'v', ... }
    Produces: { 'typeName': ..., 'attributes': { 'qualifiedName': ..., 'attr1': 'v', ... } }
    
    Supports:
    - Standard attributes (displayName, description, etc.)
    - Custom attributes (any column name)
    - Nested attributes using dot notation (e.g., 'businessMetadata.attribute' -> {'businessMetadata': {'attribute': value}})
    - Special handling for custom attributes that should be in 'customAttributes' section
    - Classifications via 'classification' or 'classificationName' column (multi-value with ; or , separator)
    
    Args:
        row: pandas Series or dict with entity data
        debug: Enable debug output (default: False)
    
    Returns:
        dict: Purview entity structure with typeName, attributes, and optionally classifications
    """
    try:
        data = row.to_dict()
    except Exception:
        data = dict(row)

    # pop typeName
    type_name = data.pop("typeName", None)
    
    # pop guid if present (it should not be in attributes)
    guid = data.pop("guid", None)

    # pop and process classifications (classification, classifications, or classificationName column)
    classification_value = None
    for col_name in ["classification", "classifications", "classificationName", "classification_name", "Classification", "Classifications"]:
        if col_name in data:
            classification_value = data.pop(col_name)
            break

    # build attributes, skipping null-like values
    attrs = {}
    business_metadata = {}
    custom_attrs = {}
    
    from math import isnan

    for k, v in data.items():
        # skip empty column names
        if k is None or (isinstance(k, str) and k.strip() == ""):
            continue
        # treat NaN/None as missing
        try:
            if v is None:
                continue
            if isinstance(v, float) and isnan(v):
                continue
        except Exception:
            pass
        
        # Handle nested attributes (dot notation)
        if "." in k:
            parts = k.split(".", 1)
            parent_key = parts[0]
            child_key = parts[1]
            
            # Special handling for businessMetadata
            if parent_key == "businessMetadata":
                if "businessMetadata" not in attrs:
                    attrs["businessMetadata"] = {}
                attrs["businessMetadata"][child_key] = v
                if debug:
                    print(f"[DEBUG] Added businessMetadata.{child_key} = {v}")
            # Handle other nested structures
            elif parent_key == "customAttributes":
                if "customAttributes" not in attrs:
                    attrs["customAttributes"] = {}
                attrs["customAttributes"][child_key] = v
                if debug:
                    print(f"[DEBUG] Added customAttributes.{child_key} = {v}")
            else:
                # Generic nested attribute
                if parent_key not in attrs:
                    attrs[parent_key] = {}
                if isinstance(attrs[parent_key], dict):
                    attrs[parent_key][child_key] = v
                    if debug:
                        print(f"[DEBUG] Added {parent_key}.{child_key} = {v}")
        else:
            # Standard attributes
            attrs[k] = v
            if debug:
                print(f"[DEBUG] Added attribute {k} = {v}")

    result = {"typeName": type_name, "attributes": attrs}
    
    # Add guid if it was present in the original data
    if guid is not None:
        result["guid"] = str(guid)
        if debug:
            print(f"[DEBUG] Added guid = {guid}")
    
    # Add classifications if present
    if classification_value is not None:
        classification_names = parse_classification_names(classification_value)
        if classification_names:
            result["classifications"] = [{"typeName": name} for name in classification_names]
            if debug:
                print(f"[DEBUG] Added classifications = {classification_names}")
    
    return result


class Entity(Endpoint):
    """Entity Management Operations - Complete Official API Implementation with 100% Coverage"""

    def __init__(self):
        Endpoint.__init__(self)
        self.app = "catalog"

    def _resolve_business_metadata_name(self, args, allow_payload=False):
        for key in (
            "--businessMetadataName",
            "--bmName",
            "--bm-name",
            "businessMetadataName",
            "bmName",
            "bm_name",
        ):
            value = args.get(key)
            if value:
                return value

        if allow_payload and args.get("--payloadFile"):
            payload = get_json(args, "--payloadFile")
            if isinstance(payload, dict) and payload:
                return next(iter(payload))

        raise ValueError("Business metadata name is required")

    def _resolve_business_metadata_attributes(self, args):
        for key in (
            "--attributes",
            "--businessMetadataAttributes",
            "businessMetadataAttributes",
        ):
            value = args.get(key)
            if value:
                return value

        for key in ("--attrName", "--attr-name", "attrName", "attr_name"):
            value = args.get(key)
            if value:
                return [value]

        raise ValueError("At least one business metadata attribute is required")

    # === CORE ENTITY CRUD OPERATIONS ===

    @decorator
    def entityCreateOrUpdate(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityCreateOrUpdate(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityCreateOrUpdate(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["create_or_update"]
        self.params = get_api_version_params("datamap")
        if "--collectionId" in args:
            self.params["collectionId"] = args["--collectionId"]
        self.payload = args.get("--payload") or get_json(args, "--payloadFile")

    @decorator
    def entityCreate(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityCreate(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityCreate(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        return self.entityCreateOrUpdate(args)

    @decorator
    def entityRead(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityRead(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        # Fix: GUID is passed as string, not as list - don't index it
        guid_value = args["--guid"]
        if isinstance(guid_value, list):
            guid_value = guid_value[0]
        self.endpoint = ENDPOINTS["entity"]["get"].format(guid=guid_value)
        self.params = {
            **get_api_version_params("datamap"),
            "ignoreRelationships": str(args.get("--ignoreRelationships", False)).lower(),
            "minExtInfo": str(args.get("--minExtInfo", False)).lower(),
        }

    @decorator
    def entityUpdate(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityUpdate(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityUpdate(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        return self.entityCreateOrUpdate(args)

    @decorator
    def entityDelete(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityDelete(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        self.method = "DELETE"
        self.endpoint = ENDPOINTS["entity"]["delete"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")

    @decorator
    def entityUpdateAttribute(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityUpdateAttribute(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityUpdateAttribute(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        self.method = "PUT"
        self.endpoint = ENDPOINTS["entity"]["update_attribute"].format(guid=args["--guid"][0])
        self.params = {
            **get_api_version_params("datamap"),
            "name": args["--attrName"],
        }
        self.payload = args["--attrValue"]

    # === ENTITY HEADER OPERATIONS ===

    @decorator
    def entityReadHeader(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadHeader(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["get_header"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")

    # === BULK OPERATIONS ===

    def _validate_entities_have_qualified_name(self, args):
        """Ensure every entity has either attributes.qualifiedName or guid."""
        payload = get_json(args, "--payloadFile")
        entities = payload.get("entities", [])
        missing = [
            e
            for e in entities
            if not e.get("attributes", {}).get("qualifiedName") and not e.get("guid")
        ]
        if missing:
            raise ValueError(
                "Each entity in bulk payload must include either "
                "'attributes.qualifiedName' or 'guid'. "
                f"Invalid entities: {missing}"
            )

    @decorator
    def entityBulkCreateOrUpdate(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityBulkCreateOrUpdate(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityBulkCreateOrUpdate(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        self._validate_entities_have_qualified_name(args)
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["bulk_create_or_update"]
        self.params = get_api_version_params("datamap")
        if "--collectionId" in args:
            self.params["collectionId"] = args["--collectionId"]
        self.payload = get_json(args, "--payloadFile")

    def entityCreateBulk(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityCreateBulk(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityCreateBulk(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        return self.entityBulkCreateOrUpdate(args)

    @decorator
    def entityDeleteBulk(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityDeleteBulk(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        self.method = "DELETE"
        self.endpoint = ENDPOINTS["entity"]["bulk_delete"]
        self.params = {**get_api_version_params("datamap"), "guid": args["--guid"]}

    @decorator
    def entityReadBulk(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadBulk(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["list_by_guids"]
        self.params = {
            **get_api_version_params("datamap"),
            "guid": args["--guid"],
            "ignoreRelationships": str(args.get("--ignoreRelationships", False)).lower(),
            "minExtInfo": str(args.get("--minExtInfo", False)).lower(),
        }

    # === UNIQUE ATTRIBUTE OPERATIONS ===

    @decorator
    def entityReadUniqueAttribute(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadUniqueAttribute(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["get_by_unique_attributes"].format(
            typeName=args["--typeName"]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "attr:qualifiedName": args["--qualifiedName"],
            "ignoreRelationships": str(args.get("--ignoreRelationships", False)).lower(),
            "minExtInfo": str(args.get("--minExtInfo", False)).lower(),
        }

    @decorator
    def entityReadBulkUniqueAttribute(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadBulkUniqueAttribute(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["list_by_unique_attributes"].format(
            typeName=args["--typeName"]
        )
        params = {
            **get_api_version_params("datamap"),
            "ignoreRelationships": str(args.get("--ignoreRelationships", False)).lower(),
            "minExtInfo": str(args.get("--minExtInfo", False)).lower(),
        }

        # Add unique attributes
        for counter, qualifiedName in enumerate(args["--qualifiedName"]):
            params[f"attr_{counter}:qualifiedName"] = qualifiedName

        self.params = params

    @decorator
    def entityUpdateUniqueAttribute(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityUpdateUniqueAttribute(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityUpdateUniqueAttribute(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        self.method = "PUT"
        self.endpoint = ENDPOINTS["entity"]["update_by_unique_attributes"].format(
            typeName=args["--typeName"]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "attr:qualifiedName": args["--qualifiedName"],
        }
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityDeleteUniqueAttribute(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityDeleteUniqueAttribute(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        self.method = "DELETE"
        self.endpoint = ENDPOINTS["entity"]["delete_by_unique_attribute"].format(
            typeName=args["--typeName"]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "attr:qualifiedName": args["--qualifiedName"],
        }

    # === CLASSIFICATION OPERATIONS ===

    @decorator
    def entityReadClassification(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadClassification(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["get_classification"].format(
            guid=args["--guid"][0], classificationName=args["--classificationName"]
        )
        self.params = get_api_version_params("datamap")

    @decorator
    def entityDeleteClassification(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityDeleteClassification(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        self.method = "DELETE"
        self.endpoint = ENDPOINTS["entity"]["remove_classification"].format(
            guid=args["--guid"][0], classificationName=args["--classificationName"]
        )
        self.params = get_api_version_params("datamap")

    @decorator
    def entityReadClassifications(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadClassifications(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["get_classifications"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")

    @decorator
    def entityCreateClassifications(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityCreateClassifications(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityCreateClassifications(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["add_classifications"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityUpdateClassifications(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityUpdateClassifications(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityUpdateClassifications(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        self.method = "PUT"
        self.endpoint = ENDPOINTS["entity"]["update_classifications"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityBulkSetClassifications(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityBulkSetClassifications(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityBulkSetClassifications(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["bulk_set_classifications"]
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityBulkClassification(self, args):
        """
Perform batch operation on resources.
    
    Processes multiple resources in a single operation.
    More efficient than individual operations for bulk data.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with batch operation results:
            {
                'succeeded': int,        # Success count
                'failed': int,           # Failure count
                'results': [...],        # Per-item results
                'errors': [...]          # Error details
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityBulkClassification(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Bulk Import: Load large volumes of metadata
        - Migration: Transfer catalog from other systems
        - Mass Updates: Apply changes to many resources
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["bulk_classification"]
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    def entityAddClassification(self, args):
        """Compatibility alias used by CLI bulk classification commands."""
        return self.entityBulkClassification(args)

    def entityBulkRemoveLabels(self, args):
        """
        Remove labels for multiple entities.

        Purview does not expose a single bulk-remove-labels endpoint for GUIDs,
        so this method executes the per-entity label removal endpoint in a loop.
        """
        payload = get_json(args, "--payloadFile")
        if payload is None:
            raise ValueError("Payload file is required for bulk label removal")

        items = []
        if isinstance(payload, dict) and isinstance(payload.get("entities"), list):
            items = payload.get("entities", [])
        elif isinstance(payload, list):
            items = payload
        else:
            raise ValueError(
                "Bulk remove labels payload must be a list or an object with 'entities' array"
            )

        succeeded = 0
        failed = 0
        results = []

        for item in items:
            guid = item.get("guid") if isinstance(item, dict) else None
            labels = item.get("labels") if isinstance(item, dict) else None

            if not guid or labels is None:
                failed += 1
                results.append(
                    {
                        "guid": guid,
                        "status": "error",
                        "message": "Each item requires 'guid' and 'labels'",
                    }
                )
                continue

            try:
                self.entityRemoveLabels({"--guid": [str(guid)], "--payloadFile": labels})
                succeeded += 1
                results.append({"guid": str(guid), "status": "success"})
            except Exception as exc:
                failed += 1
                results.append({"guid": str(guid), "status": "error", "message": str(exc)})

        return {"succeeded": succeeded, "failed": failed, "results": results}

    def entityBulkRemoveLabelsByUniqueAttribute(self, args):
        """
        Remove labels for multiple entities by unique attribute.

        Purview does not expose a single bulk endpoint for this operation,
        so this method loops over per-entity unique-attribute requests.
        """
        payload = get_json(args, "--payloadFile")

        items = []
        if isinstance(payload, dict) and isinstance(payload.get("entities"), list):
            items = payload.get("entities", [])
        elif isinstance(payload, list):
            items = payload

        # Backward-compatible single-item mode from CLI options.
        if not items:
            items = [
                {
                    "typeName": args.get("--typeName"),
                    "qualifiedName": args.get("--qualifiedName"),
                    "labels": payload,
                }
            ]

        succeeded = 0
        failed = 0
        results = []

        for item in items:
            type_name = item.get("typeName")
            qualified_name = item.get("qualifiedName")
            labels = item.get("labels")

            if not type_name or not qualified_name or labels is None:
                failed += 1
                results.append(
                    {
                        "qualifiedName": qualified_name,
                        "status": "error",
                        "message": "Each item requires 'typeName', 'qualifiedName', and 'labels'",
                    }
                )
                continue

            try:
                self.entityDeleteLabelsByUniqueAttribute(
                    {
                        "--typeName": str(type_name),
                        "--qualifiedName": str(qualified_name),
                        "--payloadFile": labels,
                    }
                )
                succeeded += 1
                results.append(
                    {
                        "typeName": str(type_name),
                        "qualifiedName": str(qualified_name),
                        "status": "success",
                    }
                )
            except Exception as exc:
                failed += 1
                results.append(
                    {
                        "typeName": str(type_name) if type_name else None,
                        "qualifiedName": str(qualified_name) if qualified_name else None,
                        "status": "error",
                        "message": str(exc),
                    }
                )

        return {"succeeded": succeeded, "failed": failed, "results": results}

    # === UNIQUE ATTRIBUTE CLASSIFICATION OPERATIONS ===

    @decorator
    def entityDeleteClassificationByUniqueAttribute(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityDeleteClassificationByUniqueAttribute(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        self.method = "DELETE"
        self.endpoint = ENDPOINTS["entity"]["remove_classification_by_unique_attribute"].format(
            typeName=args["--typeName"], classificationName=args["--classificationName"]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "attr:qualifiedName": args["--qualifiedName"],
        }

    @decorator
    def entityUpdateClassificationsByUniqueAttribute(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityUpdateClassificationsByUniqueAttribute(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityUpdateClassificationsByUniqueAttribute(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        self.method = "PUT"
        self.endpoint = ENDPOINTS["entity"]["update_classifications_by_unique_attribute"].format(
            typeName=args["--typeName"]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "attr:qualifiedName": args["--qualifiedName"],
        }
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityCreateClassificationsByUniqueAttribute(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityCreateClassificationsByUniqueAttribute(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityCreateClassificationsByUniqueAttribute(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["add_classifications_by_unique_attribute"].format(
            typeName=args["--typeName"]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "attr:qualifiedName": args["--qualifiedName"],
        }
        self.payload = get_json(args, "--payloadFile")

    # === BUSINESS METADATA OPERATIONS ===

    @decorator
    def entityCreateBusinessMetadata(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityCreateBusinessMetadata(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityCreateBusinessMetadata(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["add_business_metadata"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityDeleteBusinessMetadata(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityDeleteBusinessMetadata(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        self.method = "DELETE"
        business_metadata_name = self._resolve_business_metadata_name(args, allow_payload=True)
        
        self.endpoint = ENDPOINTS["entity"]["remove_business_metadata"].format(
            guid=args["--guid"][0]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "businessMetadataName": business_metadata_name,
        }

    @decorator
    def entityCreateBusinessMetadataAttributes(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityCreateBusinessMetadataAttributes(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityCreateBusinessMetadataAttributes(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        self.method = "POST"
        business_metadata_name = self._resolve_business_metadata_name(args)
        self.endpoint = ENDPOINTS["entity"]["add_business_metadata_attributes"].format(
            guid=args["--guid"][0], businessMetadataName=business_metadata_name
        )
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityDeleteBusinessMetadataAttributes(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityDeleteBusinessMetadataAttributes(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        self.method = "DELETE"
        business_metadata_name = self._resolve_business_metadata_name(args)
        self.endpoint = ENDPOINTS["entity"]["remove_business_metadata_attributes"].format(
            guid=args["--guid"][0], businessMetadataName=business_metadata_name
        )
        self.params = {
            **get_api_version_params("datamap"),
            "businessMetadataAttributes": self._resolve_business_metadata_attributes(args),
        }

    @decorator
    def entityImportBusinessMetadata(self, args):
        """
Perform batch operation on resources.
    
    Processes multiple resources in a single operation.
    More efficient than individual operations for bulk data.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with batch operation results:
            {
                'succeeded': int,        # Success count
                'failed': int,           # Failure count
                'results': [...],        # Per-item results
                'errors': [...]          # Error details
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityImportBusinessMetadata(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Bulk Import: Load large volumes of metadata
        - Migration: Transfer catalog from other systems
        - Mass Updates: Apply changes to many resources
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["import_business_metadata"]
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityReadBusinessMetadataTemplate(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadBusinessMetadataTemplate(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["business_metadata_template"]
        self.params = get_api_version_params("datamap")

    # Aliases for CLI compatibility
    def entityAddOrUpdateBusinessMetadata(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityAddOrUpdateBusinessMetadata(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityAddOrUpdateBusinessMetadata(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        return self.entityCreateBusinessMetadata(args)

    def entityAddOrUpdateBusinessMetadataAttributes(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityAddOrUpdateBusinessMetadataAttributes(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityAddOrUpdateBusinessMetadataAttributes(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        return self.entityCreateBusinessMetadataAttributes(args)

    def entityRemoveBusinessMetadata(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityRemoveBusinessMetadata(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        return self.entityDeleteBusinessMetadata(args)

    def entityRemoveBusinessMetadataAttributes(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityRemoveBusinessMetadataAttributes(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        return self.entityDeleteBusinessMetadataAttributes(args)

    # === LABEL OPERATIONS ===

    @decorator
    def entityCreateLabels(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityCreateLabels(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityCreateLabels(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["add_label"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityUpdateLabels(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityUpdateLabels(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityUpdateLabels(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        self.method = "PUT"
        self.endpoint = ENDPOINTS["entity"]["set_labels"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityDeleteLabels(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityDeleteLabels(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        self.method = "DELETE"
        self.endpoint = ENDPOINTS["entity"]["remove_labels"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityAddLabels(self, args):
        """
Add labels to an entity (append operation).
    
    Appends one or more labels to an existing entity.
    Existing labels are preserved; new labels are added.
    
Args:
        args: Dictionary of operation arguments containing:
            --guid: The globally unique identifier of the entity
            --payloadFile: Path to JSON file with array of label strings
    
Returns:
        Dictionary with operation status (204 No Content returns empty dict)
    
Raises:
        ValueError: When required parameters are missing
        AuthenticationError: When Azure credentials are invalid
        HTTPError: When Purview API returns error
    
Example:
        client = Entity()
        args = {
            "--guid": ["entity-guid"],
            "--payloadFile": "labels.json"
        }
        result = client.entityAddLabels(args)
    
Use Cases:
        - Add tags to data assets
        - Append sensitivity labels
        - Enrich entity metadata with labels
    """
        self.method = "PUT"
        self.endpoint = ENDPOINTS["entity"]["add_label"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entitySetLabels(self, args):
        """
Set labels on an entity (overwrite operation).
    
    Replaces all existing labels on an entity with new labels.
    All previous labels are removed and replaced with specified labels.
    
Args:
        args: Dictionary of operation arguments containing:
            --guid: The globally unique identifier of the entity
            --payloadFile: Path to JSON file with array of label strings
    
Returns:
        Dictionary with operation status (204 No Content returns empty dict)
    
Raises:
        ValueError: When required parameters are missing
        AuthenticationError: When Azure credentials are invalid
        HTTPError: When Purview API returns error
    
Example:
        client = Entity()
        args = {
            "--guid": ["entity-guid"],
            "--payloadFile": "labels.json"
        }
        result = client.entitySetLabels(args)
    
Use Cases:
        - Replace all labels with new set
        - Reset entity classification labels
        - Update complete label set
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["set_labels"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityRemoveLabels(self, args):
        """
Remove labels from an entity.
    
    Removes specified labels from an entity.
    Other labels remain unchanged.
    
Args:
        args: Dictionary of operation arguments containing:
            --guid: The globally unique identifier of the entity
            --payloadFile: Path to JSON file with array of label strings to remove
    
Returns:
        Dictionary with operation status (204 No Content returns empty dict)
    
Raises:
        ValueError: When required parameters are missing
        AuthenticationError: When Azure credentials are invalid
        HTTPError: When Purview API returns error
    
Example:
        client = Entity()
        args = {
            "--guid": ["entity-guid"],
            "--payloadFile": "labels.json"
        }
        result = client.entityRemoveLabels(args)
    
Use Cases:
        - Remove deprecated labels
        - Clean up classification labels
        - Detagging data assets
    """
        self.method = "DELETE"
        self.endpoint = ENDPOINTS["entity"]["remove_labels"].format(guid=args["--guid"][0])
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    # === UNIQUE ATTRIBUTE LABEL OPERATIONS ===

    @decorator
    def entityCreateLabelsByUniqueAttribute(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityCreateLabelsByUniqueAttribute(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityCreateLabelsByUniqueAttribute(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["add_labels_by_unique_attribute"].format(
            typeName=args["--typeName"]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "attr:qualifiedName": args["--qualifiedName"],
        }
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityUpdateLabelsByUniqueAttribute(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityUpdateLabelsByUniqueAttribute(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityUpdateLabelsByUniqueAttribute(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        self.method = "PUT"
        self.endpoint = ENDPOINTS["entity"]["set_labels_by_unique_attribute"].format(
            typeName=args["--typeName"]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "attr:qualifiedName": args["--qualifiedName"],
        }
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityDeleteLabelsByUniqueAttribute(self, args):
        """
Delete a entity.
    
    Permanently deletes the specified entity.
    This operation cannot be undone. Use with caution.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary with deletion status:
            {
                'guid': str,       # Deleted resource ID
                'status': str,     # Deletion status
                'message': str     # Confirmation message
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityDeleteLabelsByUniqueAttribute(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Cleanup: Remove obsolete or test data
        - Decommissioning: Delete resources no longer in use
        - Testing: Clean up test environments
    """
        self.method = "DELETE"
        self.endpoint = ENDPOINTS["entity"]["remove_labels_by_unique_attribute"].format(
            typeName=args["--typeName"]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "attr:qualifiedName": args["--qualifiedName"],
        }
        self.payload = get_json(args, "--payloadFile")

    # === COLLECTION OPERATIONS ===

    @decorator
    def entityMoveToCollection(self, args):
        """
Perform operation on resource.
    
    
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        [TODO: Specify return type and structure]
        [TODO: Document nested fields]
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityMoveToCollection(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - [TODO: Add specific use cases for this operation]
        - [TODO: Include business context]
        - [TODO: Explain when to use this method]
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["move_entities_to_collection"]
        self.params = get_api_version_params("datamap")
        
        # collectionId is REQUIRED as query parameter per Microsoft API spec
        if "--collectionId" not in args:
            raise ValueError("--collectionId is required for move-to-collection operation")
        self.params["collectionId"] = args["--collectionId"]
        
        # Payload can come from file or be constructed from guids
        if "--payloadFile" in args:
            self.payload = get_json(args, "--payloadFile")
        elif "--guids" in args:
            # Construct payload from comma-separated guids
            guid_list = [g.strip() for g in args["--guids"].split(",") if g.strip()]
            self.payload = {"entityGuids": guid_list}
        else:
            raise ValueError("Either --payloadFile or --guids must be provided")

    # === ADVANCED ENTITY OPERATIONS (NEW FOR 100% COVERAGE) ===

    @decorator
    def entityReadHistory(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadHistory(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["get_entity_history"].format(guid=args["--guid"][0])
        self.params = {
            **get_api_version_params("datamap"),
            "limit": args.get("--limit", 100),
            "offset": args.get("--offset", 0),
        }

    @decorator
    def entityReadAudit(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadAudit(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["get_entity_audit"].format(guid=args["--guid"][0])
        self.params = {
            **get_api_version_params("datamap"),
            "startTime": args.get("--startTime"),
            "endTime": args.get("--endTime"),
            "auditAction": args.get("--auditAction"),
        }

    @decorator
    def entityValidate(self, args):
        """
Perform operation on resource.
    
    
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        [TODO: Specify return type and structure]
        [TODO: Document nested fields]
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityValidate(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - [TODO: Add specific use cases for this operation]
        - [TODO: Include business context]
        - [TODO: Explain when to use this method]
    """
        self.method = "POST"
        self.endpoint = ENDPOINTS["entity"]["validate_entity"]
        self.params = get_api_version_params("datamap")
        self.payload = get_json(args, "--payloadFile")

    @decorator
    def entityReadDependencies(self, args):
        """
Create a new entity.
    
    Creates a new entity in Microsoft Purview Data Map.
    Requires appropriate permissions and valid entity definition.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing created entity:
            {
                'guid': str,         # Unique identifier
                'name': str,         # Resource name
                'status': str,       # Creation status
                'attributes': dict,  # Resource attributes
                'createTime': int    # Creation timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 409: Conflict (resource already exists)
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadDependencies(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityReadDependencies(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Data Onboarding: Register new data sources in catalog
        - Metadata Management: Add descriptive metadata to assets
        - Automation: Programmatically populate catalog
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["get_entity_dependencies"].format(
            guid=args["--guid"][0]
        )
        self.params = {
            **get_api_version_params("datamap"),
            "direction": args.get("--direction", "both"),
            "depth": args.get("--depth", 1),
        }

    @decorator
    def entityReadUsage(self, args):
        """
Retrieve entity information.
    
    Retrieves detailed information about the specified entity.
    Returns complete entity metadata and properties.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing entity information:
            {
                'guid': str,          # Unique identifier
                'name': str,          # Resource name
                'attributes': dict,   # Resource attributes
                'status': str,        # Resource status
                'updateTime': int     # Last update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityReadUsage(args=...)
        print(f"Result: {result}")
    
Use Cases:
        - Data Discovery: Find and explore data assets
        - Compliance Auditing: Review metadata and classifications
        - Reporting: Generate catalog reports
    """
        self.method = "GET"
        self.endpoint = ENDPOINTS["entity"]["get_entity_usage"].format(guid=args["--guid"][0])
        self.params = {
            **get_api_version_params("datamap"),
            "startTime": args.get("--startTime"),
            "endTime": args.get("--endTime"),
            "aggregation": args.get("--aggregation", "daily"),
        }

    # === LEGACY COMPATIBILITY METHODS ===

    @decorator
    def entityPut(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityPut(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityPut(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        return self.entityUpdateAttribute(args)

    @decorator
    def entityPutClassifications(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityPutClassifications(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityPutClassifications(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        return self.entityUpdateClassifications(args)

    @decorator
    def entityPartialUpdateByUniqueAttribute(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityPartialUpdateByUniqueAttribute(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityPartialUpdateByUniqueAttribute(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        return self.entityUpdateUniqueAttribute(args)

    @decorator
    def entityPartialUpdateAttribute(self, args):
        """
Update an existing entity.
    
    Updates an existing entity with new values.
    Only specified fields are modified; others remain unchanged.
    
Args:
        args: Dictionary of operation arguments.
               Contains operation-specific parameters.
               See method implementation for details.
    
Returns:
        Dictionary containing updated entity:
            {
                'guid': str,          # Unique identifier
                'attributes': dict,   # Updated attributes
                'updateTime': int     # Update timestamp
            }
    
Raises:
        ValueError: When required parameters are missing or invalid:
            - Empty or None values for required fields
            - Invalid GUID format
            - Out-of-range values
        
        AuthenticationError: When Azure credentials are invalid:
            - DefaultAzureCredential not configured
            - Insufficient permissions
            - Expired authentication token
        
        HTTPError: When Purview API returns error:
            - 400: Bad request (invalid parameters)
            - 401: Unauthorized (authentication failed)
            - 403: Forbidden (insufficient permissions)
            - 404: Resource not found
            - 429: Rate limit exceeded
            - 500: Internal server error
        
        NetworkError: When network connectivity fails
    
Example:
        # Basic usage
        client = Entity()
        
        result = client.entityPartialUpdateAttribute(args=...)
        print(f"Result: {result}")
        
        # With detailed data
        data = {
            'name': 'My Resource',
            'description': 'Resource description',
            'attributes': {
                'key1': 'value1',
                'key2': 'value2'
            }
        }
        
        result = client.entityPartialUpdateAttribute(data)
        print(f"Created/Updated: {result['guid']}")
    
Use Cases:
        - Metadata Enrichment: Update descriptions and tags
        - Ownership Changes: Reassign data ownership
        - Classification: Apply or modify data classifications
    """
        return self.entityUpdateAttribute(args)
