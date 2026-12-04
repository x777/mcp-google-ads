from typing import Annotated, Any, Dict, List, Optional, Union
from pydantic import Field
import os
import re
import json
import base64
import socket
import ipaddress
import functools
import urllib.parse
import requests
from datetime import datetime, timedelta
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow
from google.oauth2.credentials import Credentials
from google.oauth2 import service_account
from google.auth.transport.requests import Request
from google.auth.exceptions import RefreshError
import logging

# MCP
from mcp.server.fastmcp import FastMCP

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger('google_ads_server')

mcp = FastMCP(
    "google-ads-server",
    dependencies=[
        "google-auth-oauthlib",
        "google-auth",
        "requests",
        "python-dotenv"
    ]
)

# Constants and configuration
SCOPES = ['https://www.googleapis.com/auth/adwords']
API_VERSION = os.environ.get("GOOGLE_ADS_API_VERSION", "v26")  # Google Ads API version (v26 sunsets Nov 2027)

# Load environment variables
try:
    from dotenv import load_dotenv
    # Load from .env file if it exists
    load_dotenv()
    logger.info("Environment variables loaded from .env file")
except ImportError:
    logger.warning("python-dotenv not installed, skipping .env file loading")

# Get credentials from environment variables
GOOGLE_ADS_CREDENTIALS_PATH = os.environ.get("GOOGLE_ADS_CREDENTIALS_PATH")
GOOGLE_ADS_DEVELOPER_TOKEN = os.environ.get("GOOGLE_ADS_DEVELOPER_TOKEN")
GOOGLE_ADS_LOGIN_CUSTOMER_ID = os.environ.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID", "")
GOOGLE_ADS_AUTH_TYPE = os.environ.get("GOOGLE_ADS_AUTH_TYPE", "oauth")  # oauth or service_account

def format_customer_id(customer_id: str) -> str:
    """Format customer ID to ensure it's 10 digits without dashes."""
    # Convert to string if passed as integer or another type
    customer_id = str(customer_id)
    
    # Remove any quotes surrounding the customer_id (both escaped and unescaped)
    customer_id = customer_id.replace('\"', '').replace('"', '')
    
    # Remove any non-digit characters (including dashes, braces, etc.)
    customer_id = ''.join(char for char in customer_id if char.isdigit())
    
    # Ensure it's 10 digits with leading zeros if needed
    return customer_id.zfill(10)

def get_credentials():
    """
    Get and refresh OAuth credentials or service account credentials based on the auth type.
    
    This function supports two authentication methods:
    1. OAuth 2.0 (User Authentication) - For individual users or desktop applications
    2. Service Account (Server-to-Server Authentication) - For automated systems

    Returns:
        Valid credentials object to use with Google Ads API
    """
    if not GOOGLE_ADS_CREDENTIALS_PATH:
        raise ValueError("GOOGLE_ADS_CREDENTIALS_PATH environment variable not set")
    
    auth_type = GOOGLE_ADS_AUTH_TYPE.lower()
    logger.info(f"Using authentication type: {auth_type}")
    
    # Service Account authentication
    if auth_type == "service_account":
        try:
            return get_service_account_credentials()
        except Exception as e:
            logger.error(f"Error with service account authentication: {str(e)}")
            raise
    
    # OAuth 2.0 authentication (default)
    return get_oauth_credentials()

def get_service_account_credentials():
    """Get credentials using a service account key file."""
    logger.info(f"Loading service account credentials from {GOOGLE_ADS_CREDENTIALS_PATH}")
    
    if not os.path.exists(GOOGLE_ADS_CREDENTIALS_PATH):
        raise FileNotFoundError(f"Service account key file not found at {GOOGLE_ADS_CREDENTIALS_PATH}")
    
    try:
        credentials = service_account.Credentials.from_service_account_file(
            GOOGLE_ADS_CREDENTIALS_PATH, 
            scopes=SCOPES
        )
        
        # Check if impersonation is required
        impersonation_email = os.environ.get("GOOGLE_ADS_IMPERSONATION_EMAIL")
        if impersonation_email:
            logger.info(f"Impersonating user: {impersonation_email}")
            credentials = credentials.with_subject(impersonation_email)
            
        return credentials
        
    except Exception as e:
        logger.error(f"Error loading service account credentials: {str(e)}")
        raise

def get_oauth_credentials():
    """Get and refresh OAuth user credentials."""
    creds = None
    client_config = None
    
    # Path to store the refreshed token
    token_path = GOOGLE_ADS_CREDENTIALS_PATH
    if os.path.exists(token_path) and not os.path.basename(token_path).endswith('.json'):
        # If it's not explicitly a .json file, append a default name
        token_dir = os.path.dirname(token_path)
        token_path = os.path.join(token_dir, 'google_ads_token.json')
    
    # Check if token file exists and load credentials
    if os.path.exists(token_path):
        try:
            logger.info(f"Loading OAuth credentials from {token_path}")
            with open(token_path, 'r') as f:
                creds_data = json.load(f)
                # Check if this is a client config or saved credentials
                if "installed" in creds_data or "web" in creds_data:
                    client_config = creds_data
                    logger.info("Found OAuth client configuration")
                else:
                    logger.info("Found existing OAuth token")
                    creds = Credentials.from_authorized_user_info(creds_data, SCOPES)
        except json.JSONDecodeError:
            logger.warning(f"Invalid JSON in token file: {token_path}")
            creds = None
        except Exception as e:
            logger.warning(f"Error loading credentials: {str(e)}")
            creds = None
    
    # If credentials don't exist or are invalid, get new ones
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                logger.info("Refreshing expired token")
                creds.refresh(Request())
                logger.info("Token successfully refreshed")
            except RefreshError as e:
                logger.warning(f"Error refreshing token: {str(e)}, will try to get new token")
                creds = None
            except Exception as e:
                logger.error(f"Unexpected error refreshing token: {str(e)}")
                raise
        
        # If we need new credentials
        if not creds:
            # If no client_config is defined yet, create one from environment variables
            if not client_config:
                logger.info("Creating OAuth client config from environment variables")
                client_id = os.environ.get("GOOGLE_ADS_CLIENT_ID")
                client_secret = os.environ.get("GOOGLE_ADS_CLIENT_SECRET")
                
                if not client_id or not client_secret:
                    raise ValueError("GOOGLE_ADS_CLIENT_ID and GOOGLE_ADS_CLIENT_SECRET must be set if no client config file exists")
                
                client_config = {
                    "installed": {
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token",
                        "redirect_uris": ["urn:ietf:wg:oauth:2.0:oob", "http://localhost"]
                    }
                }
            
            # Run the OAuth flow
            logger.info("Starting OAuth authentication flow")
            flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
            creds = flow.run_local_server(port=0)
            logger.info("OAuth flow completed successfully")
        
        # Save the refreshed/new credentials
        try:
            logger.info(f"Saving credentials to {token_path}")
            # Ensure directory exists
            os.makedirs(os.path.dirname(token_path), exist_ok=True)
            with open(token_path, 'w') as f:
                f.write(creds.to_json())
        except Exception as e:
            logger.warning(f"Could not save credentials: {str(e)}")
    
    return creds

def get_headers(creds):
    """Get headers for Google Ads API requests."""
    if not GOOGLE_ADS_DEVELOPER_TOKEN:
        raise ValueError("GOOGLE_ADS_DEVELOPER_TOKEN environment variable not set")
    
    # Handle different credential types
    if isinstance(creds, service_account.Credentials):
        # For service account, we need to get a new bearer token
        auth_req = Request()
        creds.refresh(auth_req)
        token = creds.token
    else:
        # For OAuth credentials, check if token needs refresh
        if not creds.valid:
            if creds.expired and creds.refresh_token:
                try:
                    logger.info("Refreshing expired OAuth token in get_headers")
                    creds.refresh(Request())
                    logger.info("Token successfully refreshed in get_headers")
                except RefreshError as e:
                    logger.error(f"Error refreshing token in get_headers: {str(e)}")
                    raise ValueError(f"Failed to refresh OAuth token: {str(e)}")
                except Exception as e:
                    logger.error(f"Unexpected error refreshing token in get_headers: {str(e)}")
                    raise
            else:
                raise ValueError("OAuth credentials are invalid and cannot be refreshed")
        
        token = creds.token
        
    headers = {
        'Authorization': f'Bearer {token}',
        'developer-token': GOOGLE_ADS_DEVELOPER_TOKEN,
        'content-type': 'application/json'
    }
    
    if GOOGLE_ADS_LOGIN_CUSTOMER_ID:
        headers['login-customer-id'] = format_customer_id(GOOGLE_ADS_LOGIN_CUSTOMER_ID)
    
    return headers

@mcp.tool()
async def list_accounts() -> str:
    """
    Lists all accessible Google Ads accounts.
    
    This is typically the first command you should run to identify which accounts 
    you have access to. The returned account IDs can be used in subsequent commands.
    
    Returns:
        A formatted list of all Google Ads accounts accessible with your credentials
    """
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers:listAccessibleCustomers"
        response = requests.get(url, headers=headers)
        
        if response.status_code != 200:
            return f"Error accessing accounts: {response.text}"
        
        customers = response.json()
        if not customers.get('resourceNames'):
            return "No accessible accounts found."
        
        # Format the results
        result_lines = ["Accessible Google Ads Accounts:"]
        result_lines.append("-" * 50)
        
        for resource_name in customers['resourceNames']:
            customer_id = resource_name.split('/')[-1]
            formatted_id = format_customer_id(customer_id)
            result_lines.append(f"Account ID: {formatted_id}")
        
        return "\n".join(result_lines)
    
    except Exception as e:
        return f"Error listing accounts: {str(e)}"

@mcp.tool()
async def execute_gaql_query(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'"),
    query: str = Field(description="Valid GAQL query string following Google Ads Query Language syntax")
) -> str:
    """
    Execute a custom GAQL (Google Ads Query Language) query.
    
    This tool allows you to run any valid GAQL query against the Google Ads API.
    
    Args:
        customer_id: The Google Ads customer ID as a string (10 digits, no dashes)
        query: The GAQL query to execute (must follow GAQL syntax)
        
    Returns:
        Formatted query results or error message
        
    Example:
        customer_id: "1234567890"
        query: "SELECT campaign.id, campaign.name FROM campaign LIMIT 10"
    """
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        
        formatted_customer_id = format_customer_id(customer_id)
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_customer_id}/googleAds:search"
        
        payload = {"query": query}
        response = requests.post(url, headers=headers, json=payload)
        
        if response.status_code != 200:
            return f"Error executing query: {response.text}"
        
        results = response.json()
        if not results.get('results'):
            return "No results found for the query."
        
        # Format the results as a table
        result_lines = [f"Query Results for Account {formatted_customer_id}:"]
        result_lines.append("-" * 80)
        
        # Get field names from the first result
        fields = []
        first_result = results['results'][0]
        for key in first_result:
            if isinstance(first_result[key], dict):
                for subkey in first_result[key]:
                    fields.append(f"{key}.{subkey}")
            else:
                fields.append(key)
        
        # Add header
        result_lines.append(" | ".join(fields))
        result_lines.append("-" * 80)
        
        # Add data rows
        for result in results['results']:
            row_data = []
            for field in fields:
                if "." in field:
                    parent, child = field.split(".")
                    value = str(result.get(parent, {}).get(child, ""))
                else:
                    value = str(result.get(field, ""))
                row_data.append(value)
            result_lines.append(" | ".join(row_data))
        
        return "\n".join(result_lines)
    
    except Exception as e:
        return f"Error executing GAQL query: {str(e)}"

@mcp.tool()
async def get_campaign_performance(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'"),
    days: int = Field(default=30, description="Number of days to look back (7, 30, 90, etc.)")
) -> str:
    """
    Get campaign performance metrics for the specified time period.
    
    RECOMMENDED WORKFLOW:
    1. First run list_accounts() to get available account IDs
    2. Then run get_account_currency() to see what currency the account uses
    3. Finally run this command to get campaign performance
    
    Args:
        customer_id: The Google Ads customer ID as a string (10 digits, no dashes)
        days: Number of days to look back (default: 30)
        
    Returns:
        Formatted table of campaign performance data
        
    Note:
        Cost values are in micros (millionths) of the account currency
        (e.g., 1000000 = 1 USD in a USD account)
        
    Example:
        customer_id: "1234567890"
        days: 14
    """
    query = f"""
        SELECT
            campaign.id,
            campaign.name,
            campaign.status,
            metrics.impressions,
            metrics.clicks,
            metrics.cost_micros,
            metrics.conversions,
            metrics.average_cpc
        FROM campaign
        WHERE segments.date DURING LAST_{days}_DAYS
        ORDER BY metrics.cost_micros DESC
        LIMIT 50
    """
    
    return await execute_gaql_query(customer_id, query)

@mcp.tool()
async def get_ad_performance(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'"),
    days: int = Field(default=30, description="Number of days to look back (7, 30, 90, etc.)")
) -> str:
    """
    Get ad performance metrics for the specified time period.
    
    RECOMMENDED WORKFLOW:
    1. First run list_accounts() to get available account IDs
    2. Then run get_account_currency() to see what currency the account uses
    3. Finally run this command to get ad performance
    
    Args:
        customer_id: The Google Ads customer ID as a string (10 digits, no dashes)
        days: Number of days to look back (default: 30)
        
    Returns:
        Formatted table of ad performance data
        
    Note:
        Cost values are in micros (millionths) of the account currency
        (e.g., 1000000 = 1 USD in a USD account)
        
    Example:
        customer_id: "1234567890"
        days: 14
    """
    query = f"""
        SELECT
            ad_group_ad.ad.id,
            ad_group_ad.ad.name,
            ad_group_ad.status,
            campaign.name,
            ad_group.name,
            metrics.impressions,
            metrics.clicks,
            metrics.cost_micros,
            metrics.conversions
        FROM ad_group_ad
        WHERE segments.date DURING LAST_{days}_DAYS
        ORDER BY metrics.impressions DESC
        LIMIT 50
    """
    
    return await execute_gaql_query(customer_id, query)

@mcp.tool()
async def run_gaql(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'"),
    query: str = Field(description="Valid GAQL query string following Google Ads Query Language syntax"),
    format: str = Field(default="table", description="Output format: 'table', 'json', or 'csv'")
) -> str:
    """
    Execute any arbitrary GAQL (Google Ads Query Language) query with custom formatting options.
    
    This is the most powerful tool for custom Google Ads data queries.
    
    Args:
        customer_id: The Google Ads customer ID as a string (10 digits, no dashes)
        query: The GAQL query to execute (any valid GAQL query)
        format: Output format ("table", "json", or "csv")
    
    Returns:
        Query results in the requested format
    
    EXAMPLE QUERIES:
    
    1. Basic campaign metrics:
        SELECT 
          campaign.name, 
          metrics.clicks, 
          metrics.impressions,
          metrics.cost_micros
        FROM campaign 
        WHERE segments.date DURING LAST_7_DAYS
    
    2. Ad group performance:
        SELECT 
          ad_group.name, 
          metrics.conversions, 
          metrics.cost_micros,
          campaign.name
        FROM ad_group 
        WHERE metrics.clicks > 100
    
    3. Keyword analysis:
        SELECT 
          keyword.text, 
          metrics.average_position, 
          metrics.ctr
        FROM keyword_view 
        ORDER BY metrics.impressions DESC
        
    4. Get conversion data:
        SELECT
          campaign.name,
          metrics.conversions,
          metrics.conversions_value,
          metrics.cost_micros
        FROM campaign
        WHERE segments.date DURING LAST_30_DAYS
        
            Note:
        Cost values are in micros (millionths) of the account currency
        (e.g., 1000000 = 1 USD in a USD account)
    """
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        
        formatted_customer_id = format_customer_id(customer_id)
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_customer_id}/googleAds:search"
        
        payload = {"query": query}
        response = requests.post(url, headers=headers, json=payload)
        
        if response.status_code != 200:
            return f"Error executing query: {response.text}"
        
        results = response.json()
        if not results.get('results'):
            return "No results found for the query."
        
        if format.lower() == "json":
            return json.dumps(results, indent=2)
        
        elif format.lower() == "csv":
            # Get field names from the first result
            fields = []
            first_result = results['results'][0]
            for key, value in first_result.items():
                if isinstance(value, dict):
                    for subkey in value:
                        fields.append(f"{key}.{subkey}")
                else:
                    fields.append(key)
            
            # Create CSV string
            csv_lines = [",".join(fields)]
            for result in results['results']:
                row_data = []
                for field in fields:
                    if "." in field:
                        parent, child = field.split(".")
                        value = str(result.get(parent, {}).get(child, "")).replace(",", ";")
                    else:
                        value = str(result.get(field, "")).replace(",", ";")
                    row_data.append(value)
                csv_lines.append(",".join(row_data))
            
            return "\n".join(csv_lines)
        
        else:  # default table format
            result_lines = [f"Query Results for Account {formatted_customer_id}:"]
            result_lines.append("-" * 100)
            
            # Get field names and maximum widths
            fields = []
            field_widths = {}
            first_result = results['results'][0]
            
            for key, value in first_result.items():
                if isinstance(value, dict):
                    for subkey in value:
                        field = f"{key}.{subkey}"
                        fields.append(field)
                        field_widths[field] = len(field)
                else:
                    fields.append(key)
                    field_widths[key] = len(key)
            
            # Calculate maximum field widths
            for result in results['results']:
                for field in fields:
                    if "." in field:
                        parent, child = field.split(".")
                        value = str(result.get(parent, {}).get(child, ""))
                    else:
                        value = str(result.get(field, ""))
                    field_widths[field] = max(field_widths[field], len(value))
            
            # Create formatted header
            header = " | ".join(f"{field:{field_widths[field]}}" for field in fields)
            result_lines.append(header)
            result_lines.append("-" * len(header))
            
            # Add data rows
            for result in results['results']:
                row_data = []
                for field in fields:
                    if "." in field:
                        parent, child = field.split(".")
                        value = str(result.get(parent, {}).get(child, ""))
                    else:
                        value = str(result.get(field, ""))
                    row_data.append(f"{value:{field_widths[field]}}")
                result_lines.append(" | ".join(row_data))
            
            return "\n".join(result_lines)
    
    except Exception as e:
        return f"Error executing GAQL query: {str(e)}"

@mcp.tool()
async def get_ad_creatives(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'")
) -> str:
    """
    Get ad creative details including headlines, descriptions, and URLs.
    
    This tool retrieves the actual ad content (headlines, descriptions) 
    for review and analysis. Great for creative audits.
    
    RECOMMENDED WORKFLOW:
    1. First run list_accounts() to get available account IDs
    2. Then run this command with the desired account ID
    
    Args:
        customer_id: The Google Ads customer ID as a string (10 digits, no dashes)
        
    Returns:
        Formatted list of ad creative details
        
    Example:
        customer_id: "1234567890"
    """
    query = """
        SELECT
            ad_group_ad.ad.id,
            ad_group_ad.ad.name,
            ad_group_ad.ad.type,
            ad_group_ad.ad.final_urls,
            ad_group_ad.status,
            ad_group_ad.ad.responsive_search_ad.headlines,
            ad_group_ad.ad.responsive_search_ad.descriptions,
            ad_group.name,
            campaign.name
        FROM ad_group_ad
        WHERE ad_group_ad.status != 'REMOVED'
        ORDER BY campaign.name, ad_group.name
        LIMIT 50
    """
    
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        
        formatted_customer_id = format_customer_id(customer_id)
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_customer_id}/googleAds:search"
        
        payload = {"query": query}
        response = requests.post(url, headers=headers, json=payload)
        
        if response.status_code != 200:
            return f"Error retrieving ad creatives: {response.text}"
        
        results = response.json()
        if not results.get('results'):
            return "No ad creatives found for this customer ID."
        
        # Format the results in a readable way
        output_lines = [f"Ad Creatives for Customer ID {formatted_customer_id}:"]
        output_lines.append("=" * 80)
        
        for i, result in enumerate(results['results'], 1):
            ad = result.get('adGroupAd', {}).get('ad', {})
            ad_group = result.get('adGroup', {})
            campaign = result.get('campaign', {})
            
            output_lines.append(f"\n{i}. Campaign: {campaign.get('name', 'N/A')}")
            output_lines.append(f"   Ad Group: {ad_group.get('name', 'N/A')}")
            output_lines.append(f"   Ad ID: {ad.get('id', 'N/A')}")
            output_lines.append(f"   Ad Name: {ad.get('name', 'N/A')}")
            output_lines.append(f"   Status: {result.get('adGroupAd', {}).get('status', 'N/A')}")
            output_lines.append(f"   Type: {ad.get('type', 'N/A')}")
            
            # Handle Responsive Search Ads
            rsa = ad.get('responsiveSearchAd', {})
            if rsa:
                if 'headlines' in rsa:
                    output_lines.append("   Headlines:")
                    for headline in rsa['headlines']:
                        output_lines.append(f"     - {headline.get('text', 'N/A')}")
                
                if 'descriptions' in rsa:
                    output_lines.append("   Descriptions:")
                    for desc in rsa['descriptions']:
                        output_lines.append(f"     - {desc.get('text', 'N/A')}")
            
            # Handle Final URLs
            final_urls = ad.get('finalUrls', [])
            if final_urls:
                output_lines.append(f"   Final URLs: {', '.join(final_urls)}")
            
            output_lines.append("-" * 80)
        
        return "\n".join(output_lines)
    
    except Exception as e:
        return f"Error retrieving ad creatives: {str(e)}"

@mcp.tool()
async def get_account_currency(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'")
) -> str:
    """
    Retrieve the default currency code used by the Google Ads account.
    
    IMPORTANT: Run this first before analyzing cost data to understand which currency
    the account uses. Cost values are always displayed in the account's currency.
    
    Args:
        customer_id: The Google Ads customer ID as a string (10 digits, no dashes)
    
    Returns:
        The account's default currency code (e.g., 'USD', 'EUR', 'GBP')
        
    Example:
        customer_id: "1234567890"
    """
    query = """
        SELECT
            customer.id,
            customer.currency_code
        FROM customer
        LIMIT 1
    """
    
    try:
        creds = get_credentials()
        
        # Force refresh if needed
        if not creds.valid:
            logger.info("Credentials not valid, attempting refresh...")
            if hasattr(creds, 'refresh_token') and creds.refresh_token:
                creds.refresh(Request())
                logger.info("Credentials refreshed successfully")
            else:
                raise ValueError("Invalid credentials and no refresh token available")
        
        headers = get_headers(creds)
        
        formatted_customer_id = format_customer_id(customer_id)
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_customer_id}/googleAds:search"
        
        payload = {"query": query}
        response = requests.post(url, headers=headers, json=payload)
        
        if response.status_code != 200:
            return f"Error retrieving account currency: {response.text}"
        
        results = response.json()
        if not results.get('results'):
            return "No account information found for this customer ID."
        
        # Extract the currency code from the results
        customer = results['results'][0].get('customer', {})
        currency_code = customer.get('currencyCode', 'Not specified')
        
        return f"Account {formatted_customer_id} uses currency: {currency_code}"
    
    except Exception as e:
        logger.error(f"Error retrieving account currency: {str(e)}")
        return f"Error retrieving account currency: {str(e)}"

@mcp.resource("gaql://reference")
def gaql_reference() -> str:
    """Google Ads Query Language (GAQL) reference documentation."""
    return """
    # Google Ads Query Language (GAQL) Reference
    
    GAQL is similar to SQL but with specific syntax for Google Ads. Here's a quick reference:
    
    ## Basic Query Structure
    ```
    SELECT field1, field2, ... 
    FROM resource_type
    WHERE condition
    ORDER BY field [ASC|DESC]
    LIMIT n
    ```
    
    ## Common Field Types
    
    ### Resource Fields
    - campaign.id, campaign.name, campaign.status
    - ad_group.id, ad_group.name, ad_group.status
    - ad_group_ad.ad.id, ad_group_ad.ad.final_urls
    - keyword.text, keyword.match_type
    
    ### Metric Fields
    - metrics.impressions
    - metrics.clicks
    - metrics.cost_micros
    - metrics.conversions
    - metrics.ctr
    - metrics.average_cpc
    
    ### Segment Fields
    - segments.date
    - segments.device
    - segments.day_of_week
    
    ## Common WHERE Clauses
    
    ### Date Ranges
    - WHERE segments.date DURING LAST_7_DAYS
    - WHERE segments.date DURING LAST_30_DAYS
    - WHERE segments.date BETWEEN '2023-01-01' AND '2023-01-31'
    
    ### Filtering
    - WHERE campaign.status = 'ENABLED'
    - WHERE metrics.clicks > 100
    - WHERE campaign.name LIKE '%Brand%'
    
    ## Tips
    - Always check account currency before analyzing cost data
    - Cost values are in micros (millionths): 1000000 = 1 unit of currency
    - Use LIMIT to avoid large result sets
    """

@mcp.prompt("google_ads_workflow")
def google_ads_workflow() -> str:
    """Provides guidance on the recommended workflow for using Google Ads tools."""
    return """
    I'll help you analyze your Google Ads account data. Here's the recommended workflow:
    
    1. First, let's list all the accounts you have access to:
       - Run the `list_accounts()` tool to get available account IDs
    
    2. Before analyzing cost data, let's check which currency the account uses:
       - Run `get_account_currency(customer_id="ACCOUNT_ID")` with your selected account
    
    3. Now we can explore the account data:
       - For campaign performance: `get_campaign_performance(customer_id="ACCOUNT_ID", days=30)`
       - For ad performance: `get_ad_performance(customer_id="ACCOUNT_ID", days=30)`
       - For ad creative review: `get_ad_creatives(customer_id="ACCOUNT_ID")`
    
    4. For custom queries, use the GAQL query tool:
       - `run_gaql(customer_id="ACCOUNT_ID", query="YOUR_QUERY", format="table")`
    
    5. Let me know if you have specific questions about:
       - Campaign performance
       - Ad performance
       - Keywords
       - Budgets
       - Conversions
    
    Important: Always provide the customer_id as a string.
    For example: customer_id="1234567890"
    """

@mcp.prompt("gaql_help")
def gaql_help() -> str:
    """Provides assistance for writing GAQL queries."""
    return """
    I'll help you write a Google Ads Query Language (GAQL) query. Here are some examples to get you started:
    
    ## Get campaign performance last 30 days
    ```
    SELECT
      campaign.id,
      campaign.name,
      campaign.status,
      metrics.impressions,
      metrics.clicks,
      metrics.cost_micros,
      metrics.conversions
    FROM campaign
    WHERE segments.date DURING LAST_30_DAYS
    ORDER BY metrics.cost_micros DESC
    ```
    
    ## Get keyword performance
    ```
    SELECT
      keyword.text,
      keyword.match_type,
      metrics.impressions,
      metrics.clicks,
      metrics.cost_micros,
      metrics.conversions
    FROM keyword_view
    WHERE segments.date DURING LAST_30_DAYS
    ORDER BY metrics.clicks DESC
    ```
    
    ## Get ads with poor performance
    ```
    SELECT
      ad_group_ad.ad.id,
      ad_group_ad.ad.name,
      campaign.name,
      ad_group.name,
      metrics.impressions,
      metrics.clicks,
      metrics.conversions
    FROM ad_group_ad
    WHERE 
      segments.date DURING LAST_30_DAYS
      AND metrics.impressions > 1000
      AND metrics.ctr < 0.01
    ORDER BY metrics.impressions DESC
    ```
    
    Once you've chosen a query, use it with:
    ```
    run_gaql(customer_id="YOUR_ACCOUNT_ID", query="YOUR_QUERY_HERE")
    ```
    
    Remember:
    - Always provide the customer_id as a string
    - Cost values are in micros (1,000,000 = 1 unit of currency)
    - Use LIMIT to avoid large result sets
    - Check the account currency before analyzing cost data
    """

@mcp.tool()
async def get_image_assets(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'"),
    limit: int = Field(default=50, description="Maximum number of image assets to return")
) -> str:
    """
    Retrieve all image assets in the account including their full-size URLs.
    
    This tool allows you to get details about image assets used in your Google Ads account,
    including the URLs to download the full-size images for further processing or analysis.
    
    RECOMMENDED WORKFLOW:
    1. First run list_accounts() to get available account IDs
    2. Then run this command with the desired account ID
    
    Args:
        customer_id: The Google Ads customer ID as a string (10 digits, no dashes)
        limit: Maximum number of image assets to return (default: 50)
        
    Returns:
        Formatted list of image assets with their download URLs
        
    Example:
        customer_id: "1234567890"
        limit: 100
    """
    query = f"""
        SELECT
            asset.id,
            asset.name,
            asset.type,
            asset.image_asset.full_size.url,
            asset.image_asset.full_size.height_pixels,
            asset.image_asset.full_size.width_pixels,
            asset.image_asset.file_size
        FROM
            asset
        WHERE
            asset.type = 'IMAGE'
        LIMIT {limit}
    """
    
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        
        formatted_customer_id = format_customer_id(customer_id)
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_customer_id}/googleAds:search"
        
        payload = {"query": query}
        response = requests.post(url, headers=headers, json=payload)
        
        if response.status_code != 200:
            return f"Error retrieving image assets: {response.text}"
        
        results = response.json()
        if not results.get('results'):
            return "No image assets found for this customer ID."
        
        # Format the results in a readable way
        output_lines = [f"Image Assets for Customer ID {formatted_customer_id}:"]
        output_lines.append("=" * 80)
        
        for i, result in enumerate(results['results'], 1):
            asset = result.get('asset', {})
            image_asset = asset.get('imageAsset', {})
            full_size = image_asset.get('fullSize', {})
            
            output_lines.append(f"\n{i}. Asset ID: {asset.get('id', 'N/A')}")
            output_lines.append(f"   Name: {asset.get('name', 'N/A')}")
            
            if full_size:
                output_lines.append(f"   Image URL: {full_size.get('url', 'N/A')}")
                output_lines.append(f"   Dimensions: {full_size.get('widthPixels', 'N/A')} x {full_size.get('heightPixels', 'N/A')} px")
            
            file_size = image_asset.get('fileSize', 'N/A')
            if file_size != 'N/A':
                # Convert to KB for readability
                file_size_kb = int(file_size) / 1024
                output_lines.append(f"   File Size: {file_size_kb:.2f} KB")
            
            output_lines.append("-" * 80)
        
        return "\n".join(output_lines)
    
    except Exception as e:
        return f"Error retrieving image assets: {str(e)}"

@mcp.tool()
async def download_image_asset(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'"),
    asset_id: str = Field(description="The ID of the image asset to download"),
    output_dir: str = Field(default="./ad_images", description="Directory to save the downloaded image")
) -> str:
    """
    Download a specific image asset from a Google Ads account.
    
    This tool allows you to download the full-size version of an image asset
    for further processing, analysis, or backup.
    
    RECOMMENDED WORKFLOW:
    1. First run list_accounts() to get available account IDs
    2. Then run get_image_assets() to get available image asset IDs
    3. Finally use this command to download specific images
    
    Args:
        customer_id: The Google Ads customer ID as a string (10 digits, no dashes)
        asset_id: The ID of the image asset to download
        output_dir: Directory where the image should be saved (default: ./ad_images)
        
    Returns:
        Status message indicating success or failure of the download
        
    Example:
        customer_id: "1234567890"
        asset_id: "12345"
        output_dir: "./my_ad_images"
    """
    query = f"""
        SELECT
            asset.id,
            asset.name,
            asset.image_asset.full_size.url
        FROM
            asset
        WHERE
            asset.type = 'IMAGE'
            AND asset.id = {asset_id}
        LIMIT 1
    """
    
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        
        formatted_customer_id = format_customer_id(customer_id)
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_customer_id}/googleAds:search"
        
        payload = {"query": query}
        response = requests.post(url, headers=headers, json=payload)
        
        if response.status_code != 200:
            return f"Error retrieving image asset: {response.text}"
        
        results = response.json()
        if not results.get('results'):
            return f"No image asset found with ID {asset_id}"
        
        # Extract the image URL
        asset = results['results'][0].get('asset', {})
        image_url = asset.get('imageAsset', {}).get('fullSize', {}).get('url')
        asset_name = asset.get('name', f"image_{asset_id}")
        
        if not image_url:
            return f"No download URL found for image asset ID {asset_id}"
        
        # Validate and sanitize the output directory to prevent path traversal
        try:
            # Get the base directory (current working directory)
            base_dir = Path.cwd()
            # Resolve the output directory to an absolute path
            resolved_output_dir = Path(output_dir).resolve()
            
            # Ensure the resolved path is within or under the current working directory
            # This prevents path traversal attacks like "../../../etc"
            try:
                resolved_output_dir.relative_to(base_dir)
            except ValueError:
                # If the path is not relative to base_dir, use the default safe directory
                resolved_output_dir = base_dir / "ad_images"
                logger.warning(f"Invalid output directory '{output_dir}' - using default './ad_images'")
            
            # Create output directory if it doesn't exist
            resolved_output_dir.mkdir(parents=True, exist_ok=True)
            
        except Exception as e:
            return f"Error creating output directory: {str(e)}"
        
        # Download the image
        image_response = requests.get(image_url)
        if image_response.status_code != 200:
            return f"Failed to download image: HTTP {image_response.status_code}"
        
        # Clean the filename to be safe for filesystem
        safe_name = ''.join(c for c in asset_name if c.isalnum() or c in ' ._-')
        filename = f"{asset_id}_{safe_name}.jpg"
        file_path = resolved_output_dir / filename
        
        # Save the image
        with open(file_path, 'wb') as f:
            f.write(image_response.content)
        
        return f"Successfully downloaded image asset {asset_id} to {file_path}"
    
    except Exception as e:
        return f"Error downloading image asset: {str(e)}"

@mcp.tool()
async def get_asset_usage(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'"),
    asset_id: str = Field(default=None, description="Optional: specific asset ID to look up (leave empty to get all image assets)"),
    asset_type: str = Field(default="IMAGE", description="Asset type to search for ('IMAGE', 'TEXT', 'VIDEO', etc.)")
) -> str:
    """
    Find where specific assets are being used in campaigns, ad groups, and ads.
    
    This tool helps you analyze how assets are linked to campaigns and ads across your account,
    which is useful for creative analysis and optimization.
    
    RECOMMENDED WORKFLOW:
    1. First run list_accounts() to get available account IDs
    2. Run get_image_assets() to see available assets
    3. Use this command to see where specific assets are used
    
    Args:
        customer_id: The Google Ads customer ID as a string (10 digits, no dashes)
        asset_id: Optional specific asset ID to look up (leave empty to get all assets of the specified type)
        asset_type: Type of asset to search for (default: 'IMAGE')
        
    Returns:
        Formatted report showing where assets are used in the account
        
    Example:
        customer_id: "1234567890"
        asset_id: "12345"
        asset_type: "IMAGE"
    """
    # Build the query based on whether a specific asset ID was provided
    where_clause = f"asset.type = '{asset_type}'"
    if asset_id:
        where_clause += f" AND asset.id = {asset_id}"
    
    # First get the assets themselves
    assets_query = f"""
        SELECT
            asset.id,
            asset.name,
            asset.type
        FROM
            asset
        WHERE
            {where_clause}
        LIMIT 100
    """
    
    # Then get the associations between assets and campaigns/ad groups
    # Try using campaign_asset instead of asset_link
    associations_query = f"""
        SELECT
            campaign.id,
            campaign.name,
            asset.id,
            asset.name,
            asset.type
        FROM
            campaign_asset
        WHERE
            {where_clause}
        LIMIT 500
    """

    # Also try ad_group_asset for ad group level information
    ad_group_query = f"""
        SELECT
            ad_group.id,
            ad_group.name,
            asset.id,
            asset.name,
            asset.type
        FROM
            ad_group_asset
        WHERE
            {where_clause}
        LIMIT 500
    """
    
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        
        formatted_customer_id = format_customer_id(customer_id)
        
        # First get the assets
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_customer_id}/googleAds:search"
        payload = {"query": assets_query}
        assets_response = requests.post(url, headers=headers, json=payload)
        
        if assets_response.status_code != 200:
            return f"Error retrieving assets: {assets_response.text}"
        
        assets_results = assets_response.json()
        if not assets_results.get('results'):
            return f"No {asset_type} assets found for this customer ID."
        
        # Now get the associations
        payload = {"query": associations_query}
        assoc_response = requests.post(url, headers=headers, json=payload)
        
        if assoc_response.status_code != 200:
            return f"Error retrieving asset associations: {assoc_response.text}"
        
        assoc_results = assoc_response.json()
        
        # Format the results in a readable way
        output_lines = [f"Asset Usage for Customer ID {formatted_customer_id}:"]
        output_lines.append("=" * 80)
        
        # Create a dictionary to organize asset usage by asset ID
        asset_usage = {}
        
        # Initialize the asset usage dictionary with basic asset info
        for result in assets_results.get('results', []):
            asset = result.get('asset', {})
            asset_id = asset.get('id')
            if asset_id:
                asset_usage[asset_id] = {
                    'name': asset.get('name', 'Unnamed asset'),
                    'type': asset.get('type', 'Unknown'),
                    'usage': []
                }
        
        # Add usage information from the associations
        for result in assoc_results.get('results', []):
            asset = result.get('asset', {})
            asset_id = asset.get('id')
            
            if asset_id and asset_id in asset_usage:
                campaign = result.get('campaign', {})
                ad_group = result.get('adGroup', {})
                ad = result.get('adGroupAd', {}).get('ad', {}) if 'adGroupAd' in result else {}
                asset_link = result.get('assetLink', {})
                
                usage_info = {
                    'campaign_id': campaign.get('id', 'N/A'),
                    'campaign_name': campaign.get('name', 'N/A'),
                    'ad_group_id': ad_group.get('id', 'N/A'),
                    'ad_group_name': ad_group.get('name', 'N/A'),
                    'ad_id': ad.get('id', 'N/A') if ad else 'N/A',
                    'ad_name': ad.get('name', 'N/A') if ad else 'N/A'
                }
                
                asset_usage[asset_id]['usage'].append(usage_info)
        
        # Format the output
        for asset_id, info in asset_usage.items():
            output_lines.append(f"\nAsset ID: {asset_id}")
            output_lines.append(f"Name: {info['name']}")
            output_lines.append(f"Type: {info['type']}")
            
            if info['usage']:
                output_lines.append("\nUsed in:")
                output_lines.append("-" * 60)
                output_lines.append(f"{'Campaign':<30} | {'Ad Group':<30}")
                output_lines.append("-" * 60)
                
                for usage in info['usage']:
                    campaign_str = f"{usage['campaign_name']} ({usage['campaign_id']})"
                    ad_group_str = f"{usage['ad_group_name']} ({usage['ad_group_id']})"
                    
                    output_lines.append(f"{campaign_str[:30]:<30} | {ad_group_str[:30]:<30}")
            
            output_lines.append("=" * 80)
        
        return "\n".join(output_lines)
    
    except Exception as e:
        return f"Error retrieving asset usage: {str(e)}"

@mcp.tool()
async def analyze_image_assets(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'"),
    days: int = Field(default=30, description="Number of days to look back (7, 30, 90, etc.)")
) -> str:
    """
    Analyze image assets with their performance metrics across campaigns.
    
    This comprehensive tool helps you understand which image assets are performing well
    by showing metrics like impressions, clicks, and conversions for each image.
    
    RECOMMENDED WORKFLOW:
    1. First run list_accounts() to get available account IDs
    2. Then run get_account_currency() to see what currency the account uses
    3. Finally run this command to analyze image asset performance
    
    Args:
        customer_id: The Google Ads customer ID as a string (10 digits, no dashes)
        days: Number of days to look back (default: 30)
        
    Returns:
        Detailed report of image assets and their performance metrics
        
    Example:
        customer_id: "1234567890"
        days: 14
    """
    # Make sure to use a valid date range format
    # Valid formats are: LAST_7_DAYS, LAST_14_DAYS, LAST_30_DAYS, etc. (with underscores)
    if days == 7:
        date_range = "LAST_7_DAYS"
    elif days == 14:
        date_range = "LAST_14_DAYS"
    elif days == 30:
        date_range = "LAST_30_DAYS"
    else:
        # Default to 30 days if not a standard range
        date_range = "LAST_30_DAYS"
        
    query = f"""
        SELECT
            asset.id,
            asset.name,
            asset.image_asset.full_size.url,
            asset.image_asset.full_size.width_pixels,
            asset.image_asset.full_size.height_pixels,
            campaign.name,
            metrics.impressions,
            metrics.clicks,
            metrics.conversions,
            metrics.cost_micros
        FROM
            campaign_asset
        WHERE
            asset.type = 'IMAGE'
            AND segments.date DURING LAST_30_DAYS
        ORDER BY
            metrics.impressions DESC
        LIMIT 200
    """
    
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        
        formatted_customer_id = format_customer_id(customer_id)
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_customer_id}/googleAds:search"
        
        payload = {"query": query}
        response = requests.post(url, headers=headers, json=payload)
        
        if response.status_code != 200:
            return f"Error analyzing image assets: {response.text}"
        
        results = response.json()
        if not results.get('results'):
            return "No image asset performance data found for this customer ID and time period."
        
        # Group results by asset ID
        assets_data = {}
        for result in results.get('results', []):
            asset = result.get('asset', {})
            asset_id = asset.get('id')
            
            if asset_id not in assets_data:
                assets_data[asset_id] = {
                    'name': asset.get('name', f"Asset {asset_id}"),
                    'url': asset.get('imageAsset', {}).get('fullSize', {}).get('url', 'N/A'),
                    'dimensions': f"{asset.get('imageAsset', {}).get('fullSize', {}).get('widthPixels', 'N/A')} x {asset.get('imageAsset', {}).get('fullSize', {}).get('heightPixels', 'N/A')}",
                    'impressions': 0,
                    'clicks': 0,
                    'conversions': 0,
                    'cost_micros': 0,
                    'campaigns': set(),
                    'ad_groups': set()
                }
            
            # Aggregate metrics
            metrics = result.get('metrics', {})
            assets_data[asset_id]['impressions'] += int(metrics.get('impressions', 0))
            assets_data[asset_id]['clicks'] += int(metrics.get('clicks', 0))
            assets_data[asset_id]['conversions'] += float(metrics.get('conversions', 0))
            assets_data[asset_id]['cost_micros'] += int(metrics.get('costMicros', 0))
            
            # Add campaign and ad group info
            campaign = result.get('campaign', {})
            ad_group = result.get('adGroup', {})
            
            if campaign.get('name'):
                assets_data[asset_id]['campaigns'].add(campaign.get('name'))
            if ad_group.get('name'):
                assets_data[asset_id]['ad_groups'].add(ad_group.get('name'))
        
        # Format the results
        output_lines = [f"Image Asset Performance Analysis for Customer ID {formatted_customer_id} (Last {days} days):"]
        output_lines.append("=" * 100)
        
        # Sort assets by impressions (highest first)
        sorted_assets = sorted(assets_data.items(), key=lambda x: x[1]['impressions'], reverse=True)
        
        for asset_id, data in sorted_assets:
            output_lines.append(f"\nAsset ID: {asset_id}")
            output_lines.append(f"Name: {data['name']}")
            output_lines.append(f"Dimensions: {data['dimensions']}")
            
            # Calculate CTR if there are impressions
            ctr = (data['clicks'] / data['impressions'] * 100) if data['impressions'] > 0 else 0
            
            # Format metrics
            output_lines.append(f"\nPerformance Metrics:")
            output_lines.append(f"  Impressions: {data['impressions']:,}")
            output_lines.append(f"  Clicks: {data['clicks']:,}")
            output_lines.append(f"  CTR: {ctr:.2f}%")
            output_lines.append(f"  Conversions: {data['conversions']:.2f}")
            output_lines.append(f"  Cost (micros): {data['cost_micros']:,}")
            
            # Show where it's used
            output_lines.append(f"\nUsed in {len(data['campaigns'])} campaigns:")
            for campaign in list(data['campaigns'])[:5]:  # Show first 5 campaigns
                output_lines.append(f"  - {campaign}")
            if len(data['campaigns']) > 5:
                output_lines.append(f"  - ... and {len(data['campaigns']) - 5} more")
            
            # Add URL
            if data['url'] != 'N/A':
                output_lines.append(f"\nImage URL: {data['url']}")
            
            output_lines.append("-" * 100)
        
        return "\n".join(output_lines)
    
    except Exception as e:
        return f"Error analyzing image assets: {str(e)}"

@mcp.tool()
async def list_resources(
    customer_id: str = Field(description="Google Ads customer ID (10 digits, no dashes). Example: '9873186703'")
) -> str:
    """
    List valid resources that can be used in GAQL FROM clauses.
    
    Args:
        customer_id: The Google Ads customer ID as a string
        
    Returns:
        Formatted list of valid resources
    """
    # google_ads_field is not queryable through googleAds:search; it has its own
    # GoogleAdsFieldService endpoint and a FROM-less query syntax.
    try:
        creds = get_credentials()
        headers = get_headers(creds)

        url = f"https://googleads.googleapis.com/{API_VERSION}/googleAdsFields:search"
        payload = {
            "query": "SELECT name, selectable WHERE category = 'RESOURCE' ORDER BY name",
            "pageSize": 1000,
        }
        response = requests.post(url, headers=headers, json=payload)

        if response.status_code != 200:
            return f"Error listing resources: {response.text}"

        names = [r.get("name", "") for r in response.json().get("results", [])]
        if not names:
            return "No resources found."

        lines = [f"Resources usable in GAQL FROM clauses ({len(names)}):", "-" * 80]
        lines.extend(names)
        return "\n".join(lines)
    except Exception as e:
        return f"Error listing resources: {str(e)}"

# ---------------------------------------------------------------------------
# Shared helpers for write tools
# ---------------------------------------------------------------------------

# Set GOOGLE_ADS_VALIDATE_ONLY=true to force every write tool into dry-run mode.
FORCE_VALIDATE_ONLY = os.environ.get("GOOGLE_ADS_VALIDATE_ONLY", "").strip().lower() in ("1", "true", "yes")

VALIDATE_ONLY_HELP = (
    "If true, Google Ads validates the request and reports any errors, but nothing is "
    "created or changed (dry run)."
)


class DryRunOK(Exception):
    """Raised when a validate-only request passed validation; carries the user-facing message."""


class AdsApiError(Exception):
    """A Google Ads API call failed, or a tool was given unusable input."""


def _format_api_error(data: Any) -> str:
    """Turn a Google Ads error payload into a short readable message."""
    try:
        err = data.get("error", data)
        lines = []
        for detail in err.get("details", []):
            for e in detail.get("errors", []):
                code = ", ".join(f"{k}={v}" for k, v in e.get("errorCode", {}).items())
                path = ".".join(
                    str(p.get("fieldName")) + (f"[{p['index']}]" if "index" in p else "")
                    for p in e.get("location", {}).get("fieldPathElements", [])
                )
                line = f"- {e.get('message', '')} ({code})"
                if path:
                    line += f" at {path}"
                lines.append(line)
        if lines:
            return f"{err.get('status', 'ERROR')}:\n" + "\n".join(lines)
        return json.dumps(data, indent=2)
    except Exception:
        return str(data)


def _mutate_post(url: str, headers: dict, payload: dict, validate_only: Any = False):
    """
    POST used by the write tools. Non-mutate calls (searches) pass straight through.
    For mutate calls in dry-run mode, adds validateOnly and raises DryRunOK on success,
    because a validated request returns no results for the caller to read.
    """
    if ":mutate" not in url:
        return requests.post(url, headers=headers, json=payload)

    # `is True` on purpose: when a tool is called directly from Python the
    # default is a pydantic FieldInfo object, which is truthy.
    dry = validate_only is True or FORCE_VALIDATE_ONLY
    if not dry:
        return requests.post(url, headers=headers, json=payload)

    resp = requests.post(url, headers=headers, json={**payload, "validateOnly": True})
    if resp.status_code == 200:
        count = len(payload.get("operations") or payload.get("mutateOperations") or [])
        raise DryRunOK(
            f"Validation passed: {count} operation(s) would succeed. Nothing was changed.\n"
            "Note: if this tool performs several steps, only the first write step was validated."
        )
    return resp


def _api_post(path: str, payload: dict) -> dict:
    """POST to the Google Ads API and return the parsed body, raising AdsApiError on failure."""
    headers = get_headers(get_credentials())
    resp = requests.post(f"https://googleads.googleapis.com/{API_VERSION}/{path}", headers=headers, json=payload)
    try:
        data = resp.json() if resp.text else {}
    except ValueError:
        data = {"error": {"message": resp.text[:500]}}
    if resp.status_code != 200:
        raise AdsApiError(_format_api_error(data))
    return data


def _gaql(customer_id: str, query: str, max_rows: int = 10000) -> List[dict]:
    """Run a GAQL query and return all rows (follows pagination)."""
    cid = format_customer_id(customer_id)
    rows: List[dict] = []
    token = None
    while True:
        payload = {"query": query}
        if token:
            payload["pageToken"] = token
        data = _api_post(f"customers/{cid}/googleAds:search", payload)
        rows.extend(data.get("results", []))
        token = data.get("nextPageToken")
        if not token or len(rows) >= max_rows:
            return rows[:max_rows]


def _mutate(customer_id: str, service: str, operations: List[dict],
            validate_only: bool = False, partial_failure: bool = False) -> dict:
    """
    Send mutate operations. `service` is a collection such as 'campaigns', or
    'googleAds' for a multi-resource request (operations may then use temporary
    negative IDs and are applied atomically).
    """
    if not operations:
        raise AdsApiError("Nothing to do: no operations were built from the input.")
    cid = format_customer_id(customer_id)
    key = "mutateOperations" if service == "googleAds" else "operations"
    payload: Dict[str, Any] = {key: operations}
    if partial_failure:
        payload["partialFailure"] = True
    dry = validate_only is True or FORCE_VALIDATE_ONLY
    if dry:
        payload["validateOnly"] = True
    data = _api_post(f"customers/{cid}/{service}:mutate", payload)
    if dry:
        raise DryRunOK(f"Validation passed: {len(operations)} operation(s) would succeed. Nothing was changed.")
    return data


def _result_names(data: dict) -> List[str]:
    """Resource names from a mutate response (single-service or googleAds:mutate)."""
    names = []
    for r in data.get("results", []):
        if r.get("resourceName"):
            names.append(r["resourceName"])
    for r in data.get("mutateOperationResponses", []):
        for v in r.values():
            if isinstance(v, dict) and v.get("resourceName"):
                names.append(v["resourceName"])
    return names


def _partial_failure_note(data: dict) -> str:
    err = data.get("partialFailureError")
    if not err:
        return ""
    return "\nSome operations failed:\n" + _format_api_error({"error": err})


def _id(value: Any, what: str = "ID") -> str:
    """Accept a numeric ID or a resource name and return the trailing numeric ID."""
    s = str(value).strip().strip('"').strip("'")
    if "/" in s:
        s = s.rsplit("/", 1)[1]
    if not re.fullmatch(r"\d+(~\d+)*", s):
        raise AdsApiError(f"Invalid {what}: {value!r}. Expected a numeric ID or a resource name.")
    return s


def _rn(customer_id: str, collection: str, value: Any) -> str:
    """Build a resource name from an ID, or pass an existing resource name through."""
    s = str(value).strip()
    if s.startswith("customers/"):
        return s
    return f"customers/{format_customer_id(customer_id)}/{collection}/{_id(s, collection + ' ID')}"


def _split(value: Optional[str], sep: str = ",") -> List[str]:
    if not value or not isinstance(value, str):
        return []
    return [p.strip() for p in value.split(sep) if p.strip()]


def _camel(snake: str) -> str:
    head, *tail = snake.split("_")
    return head + "".join(p.capitalize() for p in tail)


def _update_op(resource_name: str, fields: Dict[str, Any]) -> dict:
    """
    Build an update operation. `fields` maps snake_case field paths
    (e.g. 'network_settings.target_google_search') to values; None values are skipped.
    """
    fields = {k: v for k, v in fields.items() if v is not None}
    if not fields:
        raise AdsApiError("Nothing to update: provide at least one field to change.")
    body: Dict[str, Any] = {"resourceName": resource_name}
    for path, value in fields.items():
        node = body
        parts = [_camel(p) for p in path.split(".")]
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = value
    return {"update": body, "updateMask": ",".join(fields)}


def _field(row: dict, path: str, default: Any = "") -> Any:
    """Read a GAQL field such as 'metrics.cost_micros' from a result row."""
    node: Any = row
    for part in path.split("."):
        if not isinstance(node, dict):
            return default
        node = node.get(_camel(part))
        if node is None:
            return default
    return node


def _money(micros: Any) -> str:
    try:
        return f"{int(micros) / 1_000_000:.2f}"
    except (TypeError, ValueError):
        return ""


def _num(value: Any, digits: int = 1) -> str:
    try:
        return f"{round(float(value), digits):g}"
    except (TypeError, ValueError):
        return "-"


_CURRENCY_CACHE: Dict[str, str] = {}


def _currency(customer_id: str) -> str:
    """Account currency code (e.g. 'UAH'); money amounts in the API are in this currency."""
    cid = format_customer_id(customer_id)
    if cid not in _CURRENCY_CACHE:
        try:
            rows = _gaql(cid, "SELECT customer.currency_code FROM customer LIMIT 1")
            _CURRENCY_CACHE[cid] = _field(rows[0], "customer.currency_code") if rows else ""
        except Exception:
            return ""  # a label is not worth failing the tool for; do not cache the failure
    return _CURRENCY_CACHE[cid]


def _cur(header: str, customer_id: str) -> str:
    """Append the account currency to a column header or label: 'Cost' -> 'Cost (UAH)'."""
    code = _currency(customer_id)
    return f"{header} ({code})" if code else header


def _table(headers: List[str], rows: List[List[Any]]) -> str:
    cells = [[str(c) for c in r] for r in rows]
    widths = [max([len(h)] + [len(r[i]) for r in cells]) for i, h in enumerate(headers)]
    line = " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    out = [line, "-" * len(line)]
    out += [" | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) for r in cells]
    return "\n".join(out)


def _date_filter(days: int) -> str:
    days = max(1, int(days))
    end = datetime.now().date()
    start = end - timedelta(days=days - 1)
    return f"segments.date BETWEEN '{start:%Y-%m-%d}' AND '{end:%Y-%m-%d}'"


def _gaql_str(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def _enum(value: Optional[str], allowed: set, what: str) -> Optional[str]:
    if value is None:
        return None
    v = str(value).strip().upper().replace(" ", "_")
    if v not in allowed:
        raise AdsApiError(f"{what} must be one of: {', '.join(sorted(allowed))}. Got {value!r}.")
    return v


def ads_tool(fn):
    """Register an MCP tool whose errors and dry-run results are returned as text."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except DryRunOK as e:
            return str(e)
        except AdsApiError as e:
            return f"Error: {e}"
        except Exception as e:
            logger.error(f"Error in {fn.__name__}: {e}")
            return f"Error: {str(e)}"
    return mcp.tool()(wrapper)


CustomerId = Annotated[str, Field(description="Google Ads customer ID (10 digits, no dashes)")]
ValidateOnly = Annotated[bool, Field(description=VALIDATE_ONLY_HELP)]


@mcp.tool()
async def create_campaign_budget(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    name: str = Field(..., description="Budget name"),
    amount_micros: int = Field(..., description="Daily budget in micros (e.g. 5000000 = 5 USD)"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Create a campaign budget. Returns the budget resource name for use in create_search_campaign.

    Args:
        customer_id: Google Ads customer ID (10 digits, no dashes)
        name: Budget name (e.g. 'Filtrix Daily Budget')
        amount_micros: Daily budget in micros — 1 USD = 1000000. Example: 5000000 = $5/day
    """
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)

        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaignBudgets:mutate"
        payload = {
            "operations": [
                {
                    "create": {
                        "name": name,
                        "deliveryMethod": "STANDARD",
                        "amountMicros": str(amount_micros)
                    }
                }
            ]
        }
        resp = _mutate_post(url, headers, payload, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error creating budget: {json.dumps(data, indent=2)}"

        resource_name = data["results"][0]["resourceName"]
        return f"Budget created successfully.\nResource name: {resource_name}\nUse this resource name in create_search_campaign."

    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in create_campaign_budget: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def create_search_campaign(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    name: str = Field(..., description="Campaign name"),
    budget_resource_name: str = Field(..., description="Budget resource name from create_campaign_budget"),
    target_google_search: bool = Field(True, description="Target Google Search"),
    target_search_network: bool = Field(True, description="Target Search Partner Network"),
    target_content_network: bool = Field(False, description="Target Display Network"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Create a Search campaign (PAUSED by default for safety review before activation).

    Args:
        customer_id: Google Ads customer ID (10 digits, no dashes)
        name: Campaign name (e.g. 'Filtrix - Brand Search')
        budget_resource_name: Resource name from create_campaign_budget (e.g. customers/123/campaignBudgets/456)
        target_google_search: Show ads on Google Search (default True)
        target_search_network: Show ads on Search Partner sites (default True)
        target_content_network: Show ads on Display Network (default False)
    """
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)

        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaigns:mutate"
        payload = {
            "operations": [
                {
                    "create": {
                        "name": name,
                        "status": "PAUSED",
                        "advertisingChannelType": "SEARCH",
                        "campaignBudget": budget_resource_name,
                        "manualCpc": {},
                        "containsEuPoliticalAdvertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
                        "networkSettings": {
                            "targetGoogleSearch": target_google_search,
                            "targetSearchNetwork": target_search_network,
                            "targetContentNetwork": target_content_network,
                            "targetPartnerSearchNetwork": False
                        }
                    }
                }
            ]
        }
        resp = _mutate_post(url, headers, payload, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error creating campaign: {json.dumps(data, indent=2)}"

        resource_name = data["results"][0]["resourceName"]
        return (
            f"Campaign '{name}' created successfully (status: PAUSED).\n"
            f"Resource name: {resource_name}\n"
            f"Next step: create an ad group using create_ad_group with this resource name."
        )

    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in create_search_campaign: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def create_ad_group(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_resource_name: str = Field(..., description="Campaign resource name from create_search_campaign"),
    name: str = Field(..., description="Ad group name"),
    cpc_bid_micros: int = Field(1000000, description="Max CPC bid in micros (default 1000000 = $1)"),
    ad_group_type: str = Field("SEARCH_STANDARD", description="SEARCH_STANDARD, DISPLAY_STANDARD, or NONE for a Demand Gen campaign"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Create an ad group in a Search campaign (default), or a Display / Demand Gen campaign via ad_group_type.

    Args:
        customer_id: Google Ads customer ID (10 digits, no dashes)
        campaign_resource_name: Resource name from create_search_campaign
        name: Ad group name (e.g. 'Stock Screener - Exact')
        cpc_bid_micros: Max CPC bid in micros — 1 USD = 1000000 (default $1)
    """
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)

        # Called directly from Python the default is a FieldInfo, hence the isinstance check.
        type_name = ad_group_type.strip().upper() if isinstance(ad_group_type, str) else "SEARCH_STANDARD"
        group_type = {} if type_name in ("", "NONE") else {"type": type_name}

        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/adGroups:mutate"
        payload = {
            "operations": [
                {
                    "create": {
                        "name": name,
                        "campaign": campaign_resource_name,
                        "status": "ENABLED",
                        **group_type,
                        "cpcBidMicros": str(cpc_bid_micros)
                    }
                }
            ]
        }
        resp = _mutate_post(url, headers, payload, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error creating ad group: {json.dumps(data, indent=2)}"

        resource_name = data["results"][0]["resourceName"]
        return (
            f"Ad group '{name}' created successfully.\n"
            f"Resource name: {resource_name}\n"
            f"Next steps:\n"
            f"  1. Add keywords: create_keywords\n"
            f"  2. Add ad: create_responsive_search_ad"
        )

    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in create_ad_group: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def create_keywords(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    ad_group_resource_name: str = Field(..., description="Ad group resource name from create_ad_group"),
    keywords: str = Field(..., description="Comma-separated keywords (e.g. 'stock screener, trade ideas alternative, backtesting tool')"),
    match_type: str = Field("EXACT", description="Match type: EXACT, PHRASE, or BROAD"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Add keywords to an ad group.

    Args:
        customer_id: Google Ads customer ID (10 digits, no dashes)
        ad_group_resource_name: Resource name from create_ad_group
        keywords: Comma-separated list of keywords
        match_type: EXACT (default), PHRASE, or BROAD
    """
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)

        keyword_list = [k.strip() for k in keywords.split(",") if k.strip()]
        if not keyword_list:
            return "Error: no keywords provided."

        valid_match_types = {"EXACT", "PHRASE", "BROAD"}
        match_type = match_type.upper()
        if match_type not in valid_match_types:
            return f"Error: match_type must be one of {valid_match_types}"

        operations = [
            {
                "create": {
                    "adGroup": ad_group_resource_name,
                    "status": "ENABLED",
                    "keyword": {
                        "text": kw,
                        "matchType": match_type
                    }
                }
            }
            for kw in keyword_list
        ]

        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/adGroupCriteria:mutate"
        payload = {"operations": operations}
        resp = _mutate_post(url, headers, payload, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error creating keywords: {json.dumps(data, indent=2)}"

        added = [r["resourceName"] for r in data.get("results", [])]
        return (
            f"Added {len(added)} keyword(s) ({match_type}) to ad group:\n"
            + "\n".join(f"  • {kw}" for kw in keyword_list)
        )

    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in create_keywords: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def create_responsive_search_ad(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    ad_group_resource_name: str = Field(..., description="Ad group resource name from create_ad_group"),
    headlines: str = Field(..., description="Pipe-separated headlines, 3–15 items, max 30 chars each (e.g. 'Stock Screener|Find Top Stocks|Backtest Any Strategy')"),
    descriptions: str = Field(..., description="Pipe-separated descriptions, 2–4 items, max 90 chars each"),
    final_url: str = Field(..., description="Landing page URL (e.g. https://filtrix.net)"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Create a Responsive Search Ad (RSA) — the standard Google Search ad format.
    Google automatically tests combinations of your headlines and descriptions.

    Args:
        customer_id: Google Ads customer ID (10 digits, no dashes)
        ad_group_resource_name: Resource name from create_ad_group
        headlines: Pipe-separated, 3–15 headlines, max 30 chars each
        descriptions: Pipe-separated, 2–4 descriptions, max 90 chars each
        final_url: Landing page URL
    """
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)

        headline_list = [h.strip() for h in headlines.split("|") if h.strip()]
        desc_list = [d.strip() for d in descriptions.split("|") if d.strip()]

        if len(headline_list) < 3:
            return "Error: at least 3 headlines required."
        if len(headline_list) > 15:
            return "Error: maximum 15 headlines allowed."
        if len(desc_list) < 2:
            return "Error: at least 2 descriptions required."
        if len(desc_list) > 4:
            return "Error: maximum 4 descriptions allowed."

        for h in headline_list:
            if len(h) > 30:
                return f"Error: headline too long (max 30 chars): '{h}' ({len(h)} chars)"
        for d in desc_list:
            if len(d) > 90:
                return f"Error: description too long (max 90 chars): '{d}' ({len(d)} chars)"

        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/adGroupAds:mutate"
        payload = {
            "operations": [
                {
                    "create": {
                        "adGroup": ad_group_resource_name,
                        "status": "ENABLED",
                        "ad": {
                            "finalUrls": [final_url],
                            "responsiveSearchAd": {
                                "headlines": [{"text": h} for h in headline_list],
                                "descriptions": [{"text": d} for d in desc_list]
                            }
                        }
                    }
                }
            ]
        }
        resp = _mutate_post(url, headers, payload, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error creating ad: {json.dumps(data, indent=2)}"

        resource_name = data["results"][0]["resourceName"]
        return (
            f"Responsive Search Ad created successfully.\n"
            f"Resource name: {resource_name}\n"
            f"Headlines ({len(headline_list)}): {', '.join(headline_list)}\n"
            f"Descriptions ({len(desc_list)}): {', '.join(desc_list)}\n"
            f"Landing page: {final_url}\n\n"
            f"Campaign is PAUSED — enable it in Google Ads UI when ready to go live."
        )

    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in create_responsive_search_ad: {e}")
        return f"Error: {str(e)}"


# ISO 3166-1 alpha-2 → Google Ads geoTargetConstant ID
# https://developers.google.com/google-ads/api/reference/data/geotargets
GEO_TARGET_CONSTANTS = {
    "US": "2840", "CA": "2124", "GB": "2826", "UK": "2826", "AU": "2036", "UA": "2804",
    "IE": "2372", "SG": "2702", "NZ": "2554", "DE": "2276", "FR": "2250",
    "ES": "2724", "IT": "2380", "NL": "2528", "SE": "2752", "NO": "2578",
    "DK": "2208", "FI": "2246", "PL": "2616", "JP": "2392", "CH": "2756",
    "AT": "2040", "BE": "2056", "PT": "2620", "MX": "2484", "BR": "2076",
    "IN": "2356", "HK": "2344", "ZA": "2710", "AE": "2784", "IL": "2376",
}

# Google Ads language constant IDs
# https://developers.google.com/google-ads/api/data/codes-formats#languages
LANGUAGE_CONSTANTS = {
    "en": "1000", "de": "1001", "fr": "1002", "es": "1003", "it": "1004",
    "ja": "1005", "nl": "1010", "pt": "1014", "sv": "1015", "ru": "1031",
    "zh": "1017", "pl": "1030", "tr": "1037", "ar": "1019", "uk": "1036",
}


@mcp.tool()
async def update_campaign_status(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_id: str = Field(..., description="Campaign ID (the numeric part — e.g. 23773808819)"),
    status: str = Field(..., description="New status: ENABLED, PAUSED, or REMOVED"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Pause, enable, or remove a campaign.

    Args:
        customer_id: Google Ads customer ID (10 digits, no dashes)
        campaign_id: Campaign ID
        status: ENABLED | PAUSED | REMOVED
    """
    status = status.upper()
    if status not in ("ENABLED", "PAUSED", "REMOVED"):
        return "Error: status must be ENABLED, PAUSED, or REMOVED."
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)
        resource_name = f"customers/{formatted_id}/campaigns/{campaign_id}"
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaigns:mutate"
        payload = {
            "operations": [{
                "update": {"resourceName": resource_name, "status": status},
                "updateMask": "status",
            }]
        }
        resp = _mutate_post(url, headers, payload, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error updating campaign: {json.dumps(data, indent=2)}"
        return f"Campaign {campaign_id} status set to {status}."
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in update_campaign_status: {e}")
        return f"Error: {str(e)}"


def _resolve_geo_targets(targets: str) -> tuple[list[tuple[str, str]], list[str]]:
    """
    Parse a comma-separated list of geo targets into (label, geo_constant_id) pairs.
    Each token is either an ISO country code from GEO_TARGET_CONSTANTS, or a raw
    numeric geo target constant ID (e.g. 1005407 for Barcelona city).
    Returns (resolved_pairs, unknown_tokens).
    """
    resolved: list[tuple[str, str]] = []
    unknown: list[str] = []
    for raw in targets.split(","):
        token = raw.strip()
        if not token:
            continue
        if token.isdigit():
            resolved.append((token, token))
        else:
            code = token.upper()
            if code in GEO_TARGET_CONSTANTS:
                resolved.append((code, GEO_TARGET_CONSTANTS[code]))
            else:
                unknown.append(token)
    return resolved, unknown


@mcp.tool()
async def add_campaign_geo_targets(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_id: str = Field(..., description="Campaign ID (the numeric part)"),
    country_codes: str = Field(..., description="Comma-separated ISO country codes (e.g. 'US,CA,GB') OR raw geo target constant IDs (e.g. '1005407' for Barcelona city). Mixed lists are OK: 'US,PT,1005407'."),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Add geographic location targets to a campaign.

    Accepts ISO country codes from the built-in map (US, CA, GB, AU, IE, SG, NZ, DE,
    FR, ES, IT, PL, PT, etc.) AND/OR raw numeric Google Ads geo target constant IDs
    for sub-country targeting (cities, regions, DMAs). Look up constant IDs at
    https://developers.google.com/google-ads/api/data/geotargets — e.g. 1005407 =
    Barcelona, 1023191 = New York.

    Args:
        customer_id: Google Ads customer ID
        campaign_id: Campaign ID
        country_codes: Comma-separated ISO codes and/or numeric geo target constant IDs
    """
    try:
        resolved, unknown = _resolve_geo_targets(country_codes)
        if unknown:
            return f"Error: unknown geo tokens {unknown}. Use ISO code (one of {sorted(GEO_TARGET_CONSTANTS.keys())}) or raw numeric geo target constant ID."
        if not resolved:
            return "Error: no geo targets provided."

        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)
        campaign_rn = f"customers/{formatted_id}/campaigns/{campaign_id}"
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaignCriteria:mutate"

        operations = [
            {
                "create": {
                    "campaign": campaign_rn,
                    "location": {"geoTargetConstant": f"geoTargetConstants/{constant_id}"}
                }
            }
            for _, constant_id in resolved
        ]
        resp = _mutate_post(url, headers, {"operations": operations}, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error adding geo targets: {json.dumps(data, indent=2)}"
        labels = ", ".join(label for label, _ in resolved)
        return f"Added {len(resolved)} geo target(s) to campaign {campaign_id}: {labels}"
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in add_campaign_geo_targets: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def remove_campaign_geo_targets(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_id: str = Field(..., description="Campaign ID (the numeric part)"),
    country_codes: str = Field(..., description="Comma-separated ISO codes and/or raw geo target constant IDs to remove. Example: 'NZ,SG,AU' or '1005407'."),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Remove geographic location targets from a campaign.

    For each token, constructs the campaign_criterion resource name as
    `{campaign_id}~{geoTargetConstantId}` and issues a remove mutation. Tokens may be
    ISO country codes (resolved via the built-in map) or raw numeric geo target
    constant IDs.

    Args:
        customer_id: Google Ads customer ID
        campaign_id: Campaign ID
        country_codes: Comma-separated ISO codes and/or numeric geo target constant IDs to drop
    """
    try:
        resolved, unknown = _resolve_geo_targets(country_codes)
        if unknown:
            return f"Error: unknown geo tokens {unknown}. Use ISO code (one of {sorted(GEO_TARGET_CONSTANTS.keys())}) or raw numeric geo target constant ID."
        if not resolved:
            return "Error: no geo targets provided."

        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaignCriteria:mutate"

        operations = [
            {"remove": f"customers/{formatted_id}/campaignCriteria/{campaign_id}~{constant_id}"}
            for _, constant_id in resolved
        ]
        resp = _mutate_post(url, headers, {"operations": operations, "partialFailure": True}, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error removing geo targets: {json.dumps(data, indent=2)}"
        partial_error = data.get("partialFailureError")
        labels = ", ".join(label for label, _ in resolved)
        if partial_error:
            return f"Partial success removing geo targets from campaign {campaign_id} ({labels}). Some targets did not exist on this campaign:\n{json.dumps(partial_error, indent=2)}"
        return f"Removed {len(resolved)} geo target(s) from campaign {campaign_id}: {labels}"
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in remove_campaign_geo_targets: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def update_ad_group_status(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    ad_group_id: str = Field(..., description="Ad group ID (the numeric part — e.g. 195660215213)"),
    status: str = Field(..., description="New status: ENABLED, PAUSED, or REMOVED"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Pause, enable, or remove a single ad group. Useful for concentrating budget on the
    best-performing ad group within a campaign.

    Args:
        customer_id: Google Ads customer ID (10 digits, no dashes)
        ad_group_id: Ad group ID
        status: ENABLED | PAUSED | REMOVED
    """
    status = status.upper()
    if status not in ("ENABLED", "PAUSED", "REMOVED"):
        return "Error: status must be ENABLED, PAUSED, or REMOVED."
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)
        resource_name = f"customers/{formatted_id}/adGroups/{ad_group_id}"
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/adGroups:mutate"
        payload = {
            "operations": [{
                "update": {"resourceName": resource_name, "status": status},
                "updateMask": "status",
            }]
        }
        resp = _mutate_post(url, headers, payload, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error updating ad group: {json.dumps(data, indent=2)}"
        return f"Ad group {ad_group_id} status set to {status}."
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in update_ad_group_status: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def add_campaign_language_targets(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_id: str = Field(..., description="Campaign ID (the numeric part)"),
    language_codes: str = Field(..., description="Comma-separated ISO 639-1 language codes (e.g. 'en' or 'en,de,fr')"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Add language targets to a campaign. By default Google targets all languages;
    adding explicit languages restricts delivery to searchers with that browser/account language.

    Args:
        customer_id: Google Ads customer ID
        campaign_id: Campaign ID
        language_codes: Comma-separated ISO 639-1 codes (en, de, fr, es, ru, uk, etc.)
    """
    try:
        codes = [c.strip().lower() for c in language_codes.split(",") if c.strip()]
        unknown = [c for c in codes if c not in LANGUAGE_CONSTANTS]
        if unknown:
            return f"Error: unknown language codes {unknown}. Supported: {sorted(LANGUAGE_CONSTANTS.keys())}"

        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)
        campaign_rn = f"customers/{formatted_id}/campaigns/{campaign_id}"
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaignCriteria:mutate"

        operations = [
            {
                "create": {
                    "campaign": campaign_rn,
                    "language": {"languageConstant": f"languageConstants/{LANGUAGE_CONSTANTS[code]}"}
                }
            }
            for code in codes
        ]
        resp = _mutate_post(url, headers, {"operations": operations}, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error adding language targets: {json.dumps(data, indent=2)}"
        return f"Added {len(codes)} language target(s) to campaign {campaign_id}: {', '.join(codes)}"
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in add_campaign_language_targets: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def add_negative_keywords(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_id: str = Field(..., description="Campaign ID (the numeric part)"),
    keywords: str = Field(..., description="Comma-separated negative keywords"),
    match_type: str = Field("BROAD", description="Match type for negatives: BROAD (default), PHRASE, or EXACT"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Add campaign-level negative keywords. These block ads from showing on any search
    containing the negative term (with the given match type).

    Args:
        customer_id: Google Ads customer ID
        campaign_id: Campaign ID
        keywords: Comma-separated negative keywords (e.g. 'free, jobs, course, youtube')
        match_type: BROAD (default — blocks any search containing all words), PHRASE, or EXACT
    """
    match_type = match_type.upper()
    if match_type not in ("BROAD", "PHRASE", "EXACT"):
        return "Error: match_type must be BROAD, PHRASE, or EXACT."
    try:
        kw_list = [k.strip() for k in keywords.split(",") if k.strip()]
        if not kw_list:
            return "Error: no keywords provided."

        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)
        campaign_rn = f"customers/{formatted_id}/campaigns/{campaign_id}"
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaignCriteria:mutate"

        operations = [
            {
                "create": {
                    "campaign": campaign_rn,
                    "negative": True,
                    "keyword": {"text": kw, "matchType": match_type},
                }
            }
            for kw in kw_list
        ]
        resp = _mutate_post(url, headers, {"operations": operations}, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error adding negative keywords: {json.dumps(data, indent=2)}"
        return f"Added {len(kw_list)} negative keyword(s) ({match_type}) to campaign {campaign_id}:\n  • " + "\n  • ".join(kw_list)
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in add_negative_keywords: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def remove_campaign_negative_keywords(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_id: str = Field(..., description="Campaign ID (the numeric part)"),
    keywords: str = Field(..., description="Comma-separated negative-keyword texts to remove (exact text match, case-sensitive)."),
    match_type: Optional[str] = Field(None, description="Optional filter — only remove negatives with this match type (BROAD | PHRASE | EXACT). If omitted, removes any match type with the given text."),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Detach (remove) campaign-level negative keywords by their exact text.

    Looks up active negative-keyword campaign criteria via GAQL, finds those
    whose keyword.text matches one of `keywords` (exact, case-sensitive). If
    `match_type` is given, only criteria with that match type are removed.
    Issues a remove mutation for each matched criterion.

    Args:
        customer_id: Google Ads customer ID
        campaign_id: Campaign ID
        keywords: Comma-separated negative-keyword texts to remove
        match_type: Optional BROAD/PHRASE/EXACT filter
    """
    try:
        wanted = [k.strip() for k in keywords.split(",") if k.strip()]
        if not wanted:
            return "Error: no keywords provided."
        mt_filter = match_type.upper() if match_type else None
        if mt_filter and mt_filter not in ("BROAD", "PHRASE", "EXACT"):
            return "Error: match_type must be BROAD, PHRASE, or EXACT."

        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)

        # 1. GAQL lookup
        query_url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/googleAds:search"
        gaql = (
            "SELECT campaign.id, campaign_criterion.resource_name, "
            "campaign_criterion.keyword.text, campaign_criterion.keyword.match_type "
            "FROM campaign_criterion "
            f"WHERE campaign.id = {campaign_id} "
            "AND campaign_criterion.type = 'KEYWORD' "
            "AND campaign_criterion.negative = TRUE"
        )
        q_resp = _mutate_post(query_url, headers, {"query": gaql}, validate_only)
        q_data = q_resp.json()
        if q_resp.status_code != 200:
            return f"Error querying existing negatives: {json.dumps(q_data, indent=2)}"

        # Build set of (text, match_type) → resource_name
        existing = {}
        for row in q_data.get("results", []):
            kw = (row.get("campaignCriterion", {}) or {}).get("keyword") or {}
            text = kw.get("text")
            mt = kw.get("matchType")
            rn = (row.get("campaignCriterion", {}) or {}).get("resourceName")
            if text and rn:
                existing[(text, mt)] = rn

        matched = []
        unmatched = []
        for w in wanted:
            hits = [(k, rn) for k, rn in existing.items()
                    if k[0] == w and (mt_filter is None or k[1] == mt_filter)]
            if hits:
                matched.extend(hits)
            else:
                unmatched.append(w)

        if not matched:
            mt_note = f" with match_type={mt_filter}" if mt_filter else ""
            return f"No matching negative keywords{mt_note} found on campaign {campaign_id}. Unmatched: {unmatched}"

        # 2. Remove
        rm_url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaignCriteria:mutate"
        ops = [{"remove": rn} for _, rn in matched]
        rm_resp = _mutate_post(rm_url, headers, {"operations": ops, "partialFailure": True}, validate_only)
        rm_data = rm_resp.json()
        if rm_resp.status_code != 200:
            return f"Error removing negatives: {json.dumps(rm_data, indent=2)}"

        removed_labels = ", ".join(f"{k[0]} ({k[1]})" for k, _ in matched)
        msg = f"Removed {len(matched)} negative keyword(s) from campaign {campaign_id}: {removed_labels}"
        if unmatched:
            msg += f"\nUnmatched: {unmatched}"
        partial_error = rm_data.get("partialFailureError")
        if partial_error:
            msg += f"\nPartial failure detail: {json.dumps(partial_error, indent=2)}"
        return msg
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in remove_campaign_negative_keywords: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def set_bidding_strategy(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_id: str = Field(..., description="Campaign ID (the numeric part)"),
    strategy: str = Field(..., description="MANUAL_CPC | MAXIMIZE_CLICKS | MAXIMIZE_CONVERSIONS | MAXIMIZE_CONVERSION_VALUE"),
    cpc_bid_ceiling_micros: int = Field(0, description="Optional CPC bid ceiling in micros (only for MAXIMIZE_CLICKS). 0 = no ceiling."),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Change a campaign's bidding strategy.

    MAXIMIZE_CLICKS with cpc_bid_ceiling_micros is the recommended strategy when you want
    Google to optimize for clicks within a CPC cap and have no conversion history yet.

    Args:
        customer_id: Google Ads customer ID
        campaign_id: Campaign ID
        strategy: One of MANUAL_CPC, MAXIMIZE_CLICKS, MAXIMIZE_CONVERSIONS, MAXIMIZE_CONVERSION_VALUE
        cpc_bid_ceiling_micros: CPC ceiling for MAXIMIZE_CLICKS (e.g. 20000000 = 20 UAH / 20 USD). 0 = unbounded.
    """
    strategy = strategy.upper()
    allowed = {"MANUAL_CPC", "MAXIMIZE_CLICKS", "MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE"}
    if strategy not in allowed:
        return f"Error: strategy must be one of {sorted(allowed)}"
    try:
        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)
        resource_name = f"customers/{formatted_id}/campaigns/{campaign_id}"
        url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaigns:mutate"

        update = {"resourceName": resource_name}
        if strategy == "MANUAL_CPC":
            update["manualCpc"] = {"enhancedCpcEnabled": False}
            update_mask = "manual_cpc.enhanced_cpc_enabled"
        elif strategy == "MAXIMIZE_CLICKS":
            target_spend = {}
            if cpc_bid_ceiling_micros > 0:
                target_spend["cpcBidCeilingMicros"] = str(cpc_bid_ceiling_micros)
            update["targetSpend"] = target_spend
            update_mask = "target_spend.cpc_bid_ceiling_micros"
        elif strategy == "MAXIMIZE_CONVERSIONS":
            update["maximizeConversions"] = {}
            update_mask = "maximize_conversions.target_cpa_micros"
        else:  # MAXIMIZE_CONVERSION_VALUE
            update["maximizeConversionValue"] = {}
            update_mask = "maximize_conversion_value.target_roas"

        payload = {"operations": [{"update": update, "updateMask": update_mask}]}
        resp = _mutate_post(url, headers, payload, validate_only)
        data = resp.json()
        if resp.status_code != 200:
            return f"Error setting bidding strategy: {json.dumps(data, indent=2)}"
        ceiling = f" (CPC ceiling: {cpc_bid_ceiling_micros} micros)" if strategy == "MAXIMIZE_CLICKS" and cpc_bid_ceiling_micros > 0 else ""
        return f"Campaign {campaign_id} bidding strategy set to {strategy}{ceiling}."
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in set_bidding_strategy: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def add_campaign_callout_assets(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_id: str = Field(..., description="Campaign ID (the numeric part)"),
    texts: str = Field(..., description="Comma-separated callout texts (each ≤ 25 chars). Example: '244K historical alerts, Backtest in seconds, Free weekly digest, Data, not signals'"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Create CalloutAsset objects and attach them to a campaign as CampaignAsset with
    fieldType=CALLOUT. Callouts are short non-clickable benefit phrases (≤ 25 chars)
    shown under the ad. Google recommends 4+ per campaign.

    Args:
        customer_id: Google Ads customer ID
        campaign_id: Campaign ID
        texts: Comma-separated callout texts. NOTE: commas inside callouts are not supported (the parameter is comma-separated)
    """
    try:
        callout_texts = [t.strip() for t in texts.split(",") if t.strip()]
        if not callout_texts:
            return "Error: no callout texts provided."
        too_long = [t for t in callout_texts if len(t) > 25]
        if too_long:
            return f"Error: callouts must be ≤ 25 chars. Too long: {too_long}"

        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)

        asset_url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/assets:mutate"
        asset_ops = [{"create": {"calloutAsset": {"calloutText": t}}} for t in callout_texts]
        asset_resp = _mutate_post(asset_url, headers, {"operations": asset_ops}, validate_only)
        asset_data = asset_resp.json()
        if asset_resp.status_code != 200:
            return f"Error creating callout assets: {json.dumps(asset_data, indent=2)}"
        asset_resource_names = [r["resourceName"] for r in asset_data.get("results", [])]

        campaign_rn = f"customers/{formatted_id}/campaigns/{campaign_id}"
        link_url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaignAssets:mutate"
        link_ops = [
            {"create": {"asset": rn, "campaign": campaign_rn, "fieldType": "CALLOUT"}}
            for rn in asset_resource_names
        ]
        link_resp = _mutate_post(link_url, headers, {"operations": link_ops}, validate_only)
        link_data = link_resp.json()
        if link_resp.status_code != 200:
            return f"Created {len(asset_resource_names)} callout assets but failed to link to campaign: {json.dumps(link_data, indent=2)}"
        return f"Added {len(callout_texts)} callout asset(s) to campaign {campaign_id}: {', '.join(repr(t) for t in callout_texts)}"
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in add_campaign_callout_assets: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def remove_campaign_callout_assets(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_id: str = Field(..., description="Campaign ID (the numeric part)"),
    texts: str = Field(..., description="Comma-separated callout texts to remove (exact match). Example: '244K historical alerts, Old callout text'."),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Detach (remove) callout assets from a campaign by their exact text.

    Looks up active CampaignAsset(field_type=CALLOUT) entries via GAQL, finds those
    whose calloutText matches one of `texts` (exact, case-sensitive), and removes
    the campaign_asset link. Underlying Asset rows are NOT deleted — they remain
    in the account and can be reused by other campaigns or re-attached later.

    Args:
        customer_id: Google Ads customer ID
        campaign_id: Campaign ID
        texts: Comma-separated callout texts to remove (each must match an existing
               callout exactly). Unmatched texts are reported but do not fail the op.
    """
    try:
        wanted = [t.strip() for t in texts.split(",") if t.strip()]
        if not wanted:
            return "Error: no callout texts provided."

        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)

        # 1. GAQL lookup of current callout campaign-assets
        query_url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/googleAds:search"
        gaql = (
            "SELECT campaign.id, campaign_asset.resource_name, asset.id, "
            "asset.callout_asset.callout_text "
            "FROM campaign_asset "
            f"WHERE campaign.id = {campaign_id} "
            "AND campaign_asset.field_type = 'CALLOUT'"
        )
        q_resp = _mutate_post(query_url, headers, {"query": gaql}, validate_only)
        q_data = q_resp.json()
        if q_resp.status_code != 200:
            return f"Error querying existing callouts: {json.dumps(q_data, indent=2)}"

        # Map text → campaign_asset resource name
        existing = {}
        for row in q_data.get("results", []):
            text = (row.get("asset", {}).get("calloutAsset") or {}).get("calloutText")
            rn = (row.get("campaignAsset") or {}).get("resourceName")
            if text and rn:
                existing[text] = rn

        matched = [(t, existing[t]) for t in wanted if t in existing]
        unmatched = [t for t in wanted if t not in existing]
        if not matched:
            return f"No matching callouts found on campaign {campaign_id}. Unmatched: {unmatched}"

        # 2. Remove the campaign_asset links
        link_url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaignAssets:mutate"
        ops = [{"remove": rn} for _, rn in matched]
        link_resp = _mutate_post(link_url, headers, {"operations": ops, "partialFailure": True}, validate_only)
        link_data = link_resp.json()
        if link_resp.status_code != 200:
            return f"Error removing callouts: {json.dumps(link_data, indent=2)}"

        removed_labels = ", ".join(repr(t) for t, _ in matched)
        msg = f"Removed {len(matched)} callout link(s) from campaign {campaign_id}: {removed_labels}"
        if unmatched:
            msg += f"\nUnmatched (no such callout on this campaign): {unmatched}"
        partial_error = link_data.get("partialFailureError")
        if partial_error:
            msg += f"\nPartial failure detail: {json.dumps(partial_error, indent=2)}"
        return msg
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in remove_campaign_callout_assets: {e}")
        return f"Error: {str(e)}"


@mcp.tool()
async def add_campaign_sitelink_assets(
    customer_id: str = Field(..., description="Google Ads customer ID (10 digits, no dashes)"),
    campaign_id: str = Field(..., description="Campaign ID (the numeric part)"),
    sitelinks_json: str = Field(..., description="JSON array of sitelinks. Each item: {link_text (≤25 chars), final_url, description1 (≤35 chars, optional), description2 (≤35 chars, optional)}. Note: if you supply description1 you MUST also supply description2. Example: '[{\"link_text\":\"Pricing\",\"final_url\":\"https://filtrix.net/pricing\",\"description1\":\"Free + paid tiers\",\"description2\":\"Cancel anytime\"}]'"),
    validate_only: bool = Field(False, description=VALIDATE_ONLY_HELP),
) -> str:
    """
    Create SitelinkAsset objects and attach them to a campaign as CampaignAsset with
    fieldType=SITELINK. Sitelinks are clickable links shown under the ad. Google
    recommends 4-6 per campaign for max display eligibility.

    Args:
        customer_id: Google Ads customer ID
        campaign_id: Campaign ID
        sitelinks_json: JSON array. Each entry needs link_text + final_url; optional description1+description2 (must come as a pair).
    """
    try:
        try:
            sitelinks = json.loads(sitelinks_json)
        except json.JSONDecodeError as e:
            return f"Error: sitelinks_json is not valid JSON: {e}"
        if not isinstance(sitelinks, list) or not sitelinks:
            return "Error: sitelinks_json must be a non-empty JSON array."

        errors: list[str] = []
        for i, s in enumerate(sitelinks):
            if not isinstance(s, dict):
                errors.append(f"item[{i}] must be an object")
                continue
            if not s.get("link_text") or not s.get("final_url"):
                errors.append(f"item[{i}] needs link_text and final_url")
                continue
            if len(s["link_text"]) > 25:
                errors.append(f"item[{i}] link_text > 25 chars: {s['link_text']!r}")
            d1, d2 = s.get("description1"), s.get("description2")
            if (d1 and not d2) or (d2 and not d1):
                errors.append(f"item[{i}] description1 and description2 must be both set or both omitted")
            if d1 and len(d1) > 35:
                errors.append(f"item[{i}] description1 > 35 chars")
            if d2 and len(d2) > 35:
                errors.append(f"item[{i}] description2 > 35 chars")
        if errors:
            return "Error(s) in sitelinks_json:\n  - " + "\n  - ".join(errors)

        creds = get_credentials()
        headers = get_headers(creds)
        formatted_id = format_customer_id(customer_id)

        asset_ops = []
        for s in sitelinks:
            sitelink_asset = {"linkText": s["link_text"]}
            if s.get("description1"):
                sitelink_asset["description1"] = s["description1"]
                sitelink_asset["description2"] = s["description2"]
            asset_ops.append({"create": {
                "finalUrls": [s["final_url"]],
                "sitelinkAsset": sitelink_asset,
            }})

        asset_url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/assets:mutate"
        asset_resp = _mutate_post(asset_url, headers, {"operations": asset_ops}, validate_only)
        asset_data = asset_resp.json()
        if asset_resp.status_code != 200:
            return f"Error creating sitelink assets: {json.dumps(asset_data, indent=2)}"
        asset_resource_names = [r["resourceName"] for r in asset_data.get("results", [])]

        campaign_rn = f"customers/{formatted_id}/campaigns/{campaign_id}"
        link_url = f"https://googleads.googleapis.com/{API_VERSION}/customers/{formatted_id}/campaignAssets:mutate"
        link_ops = [
            {"create": {"asset": rn, "campaign": campaign_rn, "fieldType": "SITELINK"}}
            for rn in asset_resource_names
        ]
        link_resp = _mutate_post(link_url, headers, {"operations": link_ops}, validate_only)
        link_data = link_resp.json()
        if link_resp.status_code != 200:
            return f"Created {len(asset_resource_names)} sitelink assets but failed to link to campaign: {json.dumps(link_data, indent=2)}"
        labels = ", ".join(s["link_text"] for s in sitelinks)
        return f"Added {len(sitelinks)} sitelink asset(s) to campaign {campaign_id}: {labels}"
    except DryRunOK as e:
        return str(e)
    except Exception as e:
        logger.error(f"Error in add_campaign_sitelink_assets: {e}")
        return f"Error: {str(e)}"


# ---------------------------------------------------------------------------
# Editing existing campaigns, ad groups, keywords and ads
# ---------------------------------------------------------------------------

@ads_tool
async def update_campaign(
    customer_id: CustomerId,
    campaign_id: Annotated[str, Field(description="Campaign ID")],
    name: Annotated[Optional[str], Field(description="New campaign name")] = None,
    status: Annotated[Optional[str], Field(description="ENABLED or PAUSED")] = None,
    start_date: Annotated[Optional[str], Field(description="New start date, YYYY-MM-DD")] = None,
    end_date: Annotated[Optional[str], Field(description="New end date, YYYY-MM-DD")] = None,
    target_google_search: Annotated[Optional[bool], Field(description="Show on Google Search")] = None,
    target_search_network: Annotated[Optional[bool], Field(description="Show on search partners")] = None,
    target_content_network: Annotated[Optional[bool], Field(description="Show on the Display Network")] = None,
    validate_only: ValidateOnly = False,
) -> str:
    """
    Change settings of an existing campaign: name, status, dates, networks.
    Only the fields you pass are changed. Use update_campaign_budget for the budget
    and set_bidding_strategy for bidding.
    """
    def _dt(value, time_part):
        if value is None:
            return None
        value = value.strip()
        return value if " " in value else f"{value} {time_part}"

    op = _update_op(_rn(customer_id, "campaigns", campaign_id), {
        "name": name,
        "status": _enum(status, {"ENABLED", "PAUSED"}, "status"),
        "start_date_time": _dt(start_date, "00:00:00"),
        "end_date_time": _dt(end_date, "23:59:59"),
        "network_settings.target_google_search": target_google_search,
        "network_settings.target_search_network": target_search_network,
        "network_settings.target_content_network": target_content_network,
    })
    _mutate(customer_id, "campaigns", [op], validate_only)
    return f"Campaign {_id(campaign_id)} updated: {op['updateMask']}"


@ads_tool
async def update_campaign_budget(
    customer_id: CustomerId,
    amount_micros: Annotated[int, Field(description="New daily budget in micros (5000000 = 5 units of account currency)")],
    campaign_id: Annotated[Optional[str], Field(description="Campaign whose budget to change (give this or budget_id)")] = None,
    budget_id: Annotated[Optional[str], Field(description="Budget ID to change directly")] = None,
    validate_only: ValidateOnly = False,
) -> str:
    """
    Change a budget amount. Pass campaign_id to change the budget that campaign uses,
    or budget_id to change a budget directly. For a normal budget the amount is per day;
    for a campaign total budget (fixed sum for the campaign's whole run) it is the total,
    and the response says which one was changed. If the budget is shared, every campaign
    using it is affected; the response says so.
    """
    cid = format_customer_id(customer_id)
    if int(amount_micros) <= 0:
        raise AdsApiError("amount_micros must be positive.")
    if budget_id:
        where = f"campaign_budget.id = {_id(budget_id)}"
        rows = _gaql(cid, "SELECT campaign_budget.resource_name, campaign_budget.amount_micros, "
                          "campaign_budget.reference_count, campaign_budget.name, "
                          "campaign_budget.period, campaign_budget.total_amount_micros "
                          f"FROM campaign_budget WHERE {where}")
        if not rows:
            raise AdsApiError(f"Budget {budget_id} not found.")
        b = rows[0]["campaignBudget"]
    elif campaign_id:
        rows = _gaql(cid, "SELECT campaign.name, campaign_budget.resource_name, campaign_budget.amount_micros, "
                          "campaign_budget.reference_count, campaign_budget.name, "
                          "campaign_budget.period, campaign_budget.total_amount_micros "
                          f"FROM campaign WHERE campaign.id = {_id(campaign_id)}")
        if not rows:
            raise AdsApiError(f"Campaign {campaign_id} not found.")
        b = rows[0]["campaignBudget"]
    else:
        raise AdsApiError("Provide campaign_id or budget_id.")

    total = b.get("period") == "CUSTOM_PERIOD"
    field, old, unit = (("total_amount_micros", b.get("totalAmountMicros"), "in total (campaign total budget)") if total
                        else ("amount_micros", b.get("amountMicros"), "per day"))
    unit = f"{_currency(cid)} {unit}".strip()
    op = _update_op(b["resourceName"], {field: str(int(amount_micros))})
    shared = int(b.get("referenceCount", 1) or 1)
    note = f"\nWarning: this budget is shared by {shared} campaigns; all of them are affected." if shared > 1 else ""
    try:
        _mutate(cid, "campaignBudgets", [op], validate_only)
    except DryRunOK as e:
        raise DryRunOK(f"{e}\nWould change {_money(old)} -> {_money(amount_micros)} {unit}.{note}")
    return f"Budget '{b.get('name', '')}' changed: {_money(old)} -> {_money(amount_micros)} {unit}.{note}"


@ads_tool
async def update_ad_group(
    customer_id: CustomerId,
    ad_group_id: Annotated[str, Field(description="Ad group ID")],
    name: Annotated[Optional[str], Field(description="New ad group name")] = None,
    status: Annotated[Optional[str], Field(description="ENABLED or PAUSED")] = None,
    cpc_bid_micros: Annotated[Optional[int], Field(description="New default max CPC bid in micros")] = None,
    validate_only: ValidateOnly = False,
) -> str:
    """Change the name, status or default CPC bid of an ad group. Only passed fields change."""
    op = _update_op(_rn(customer_id, "adGroups", ad_group_id), {
        "name": name,
        "status": _enum(status, {"ENABLED", "PAUSED"}, "status"),
        "cpc_bid_micros": None if cpc_bid_micros is None else str(int(cpc_bid_micros)),
    })
    _mutate(customer_id, "adGroups", [op], validate_only)
    return f"Ad group {_id(ad_group_id)} updated: {op['updateMask']}"


@ads_tool
async def list_ad_groups(
    customer_id: CustomerId,
    campaign_id: Annotated[Optional[str], Field(description="Only ad groups of this campaign")] = None,
    limit: Annotated[int, Field(description="Maximum rows")] = 200,
) -> str:
    """List ad groups with their IDs, status, type and default bid (removed ones are skipped)."""
    where = ["ad_group.status != 'REMOVED'"]
    if campaign_id:
        where.append(f"campaign.id = {_id(campaign_id)}")
    rows = _gaql(customer_id,
                 "SELECT campaign.id, campaign.name, ad_group.id, ad_group.name, ad_group.status, "
                 "ad_group.type, ad_group.cpc_bid_micros FROM ad_group "
                 f"WHERE {' AND '.join(where)} ORDER BY campaign.name, ad_group.name LIMIT {int(limit)}")
    if not rows:
        return "No ad groups found."
    return _table(
        ["Campaign ID", "Campaign", "Ad group ID", "Ad group", "Status", "Type", _cur("CPC bid", customer_id)],
        [[_field(r, "campaign.id"), _field(r, "campaign.name"), _field(r, "ad_group.id"), _field(r, "ad_group.name"),
          _field(r, "ad_group.status"), _field(r, "ad_group.type"), _money(_field(r, "ad_group.cpc_bid_micros"))]
         for r in rows])


@ads_tool
async def list_keywords(
    customer_id: CustomerId,
    campaign_id: Annotated[Optional[str], Field(description="Only keywords of this campaign")] = None,
    ad_group_id: Annotated[Optional[str], Field(description="Only keywords of this ad group")] = None,
    days: Annotated[int, Field(description="Days of metrics to include")] = 30,
    limit: Annotated[int, Field(description="Maximum rows")] = 200,
) -> str:
    """
    List positive keywords with the IDs needed by update_keywords / remove_keywords,
    plus status, match type, bid, quality score and metrics for the period.
    """
    where = [_date_filter(days), "ad_group_criterion.status != 'REMOVED'"]
    if campaign_id:
        where.append(f"campaign.id = {_id(campaign_id)}")
    if ad_group_id:
        where.append(f"ad_group.id = {_id(ad_group_id)}")
    rows = _gaql(customer_id,
                 "SELECT campaign.name, ad_group.id, ad_group.name, ad_group_criterion.criterion_id, "
                 "ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type, ad_group_criterion.status, "
                 "ad_group_criterion.effective_cpc_bid_micros, ad_group_criterion.quality_info.quality_score, "
                 "metrics.impressions, metrics.clicks, metrics.cost_micros, metrics.conversions "
                 f"FROM keyword_view WHERE {' AND '.join(where)} "
                 f"ORDER BY metrics.cost_micros DESC LIMIT {int(limit)}")
    if not rows:
        return "No keywords found."
    return _table(
        ["Campaign", "Ad group ID", "Ad group", "Criterion ID", "Keyword", "Match", "Status",
         _cur("Bid", customer_id), "QS", "Impr", "Clicks", _cur("Cost", customer_id), "Conv"],
        [[_field(r, "campaign.name"), _field(r, "ad_group.id"), _field(r, "ad_group.name"),
          _field(r, "ad_group_criterion.criterion_id"), _field(r, "ad_group_criterion.keyword.text"),
          _field(r, "ad_group_criterion.keyword.match_type"), _field(r, "ad_group_criterion.status"),
          _money(_field(r, "ad_group_criterion.effective_cpc_bid_micros")),
          _field(r, "ad_group_criterion.quality_info.quality_score", "-"),
          _field(r, "metrics.impressions", 0), _field(r, "metrics.clicks", 0),
          _money(_field(r, "metrics.cost_micros", 0)), _field(r, "metrics.conversions", 0)]
         for r in rows])


def _criterion_rn(customer_id: str, ad_group_id: str, criterion_id: str) -> str:
    return f"customers/{format_customer_id(customer_id)}/adGroupCriteria/{_id(ad_group_id)}~{_id(criterion_id)}"


@ads_tool
async def update_keywords(
    customer_id: CustomerId,
    ad_group_id: Annotated[str, Field(description="Ad group ID the keywords belong to")],
    criterion_ids: Annotated[str, Field(description="Comma-separated keyword criterion IDs (from list_keywords)")],
    status: Annotated[Optional[str], Field(description="ENABLED or PAUSED")] = None,
    cpc_bid_micros: Annotated[Optional[int], Field(description="New max CPC bid in micros")] = None,
    final_url: Annotated[Optional[str], Field(description="Keyword-level final URL")] = None,
    validate_only: ValidateOnly = False,
) -> str:
    """Pause/enable keywords or change their bid or final URL. Applies the same change to every listed keyword."""
    ids = _split(criterion_ids)
    fields = {
        "status": _enum(status, {"ENABLED", "PAUSED"}, "status"),
        "cpc_bid_micros": None if cpc_bid_micros is None else str(int(cpc_bid_micros)),
        "final_urls": None if final_url is None else [final_url],
    }
    ops = [_update_op(_criterion_rn(customer_id, ad_group_id, c), fields) for c in ids]
    data = _mutate(customer_id, "adGroupCriteria", ops, validate_only, partial_failure=True)
    return f"Updated {len(_result_names(data))} of {len(ids)} keyword(s): {ops[0]['updateMask']}" + _partial_failure_note(data)


@ads_tool
async def remove_keywords(
    customer_id: CustomerId,
    ad_group_id: Annotated[str, Field(description="Ad group ID the keywords belong to")],
    criterion_ids: Annotated[str, Field(description="Comma-separated keyword criterion IDs (from list_keywords)")],
    validate_only: ValidateOnly = False,
) -> str:
    """Permanently remove keywords (positive or negative) from an ad group. This cannot be undone."""
    ids = _split(criterion_ids)
    ops = [{"remove": _criterion_rn(customer_id, ad_group_id, c)} for c in ids]
    data = _mutate(customer_id, "adGroupCriteria", ops, validate_only, partial_failure=True)
    return f"Removed {len(_result_names(data))} of {len(ids)} keyword(s)." + _partial_failure_note(data)


@ads_tool
async def add_ad_group_negative_keywords(
    customer_id: CustomerId,
    ad_group_id: Annotated[str, Field(description="Ad group ID")],
    keywords: Annotated[str, Field(description="Comma-separated negative keywords")],
    match_type: Annotated[str, Field(description="EXACT, PHRASE or BROAD")] = "PHRASE",
    validate_only: ValidateOnly = False,
) -> str:
    """Add negative keywords at ad group level (add_negative_keywords works at campaign level)."""
    mt = _enum(match_type, {"EXACT", "PHRASE", "BROAD"}, "match_type")
    words = _split(keywords)
    ag = _rn(customer_id, "adGroups", ad_group_id)
    ops = [{"create": {"adGroup": ag, "negative": True, "keyword": {"text": w, "matchType": mt}}} for w in words]
    data = _mutate(customer_id, "adGroupCriteria", ops, validate_only, partial_failure=True)
    return (f"Added {len(_result_names(data))} of {len(words)} negative keyword(s) ({mt}) to ad group {_id(ad_group_id)}."
            + _partial_failure_note(data))


@ads_tool
async def update_ad_status(
    customer_id: CustomerId,
    ad_group_id: Annotated[str, Field(description="Ad group ID the ads belong to")],
    ad_ids: Annotated[str, Field(description="Comma-separated ad IDs")],
    status: Annotated[str, Field(description="ENABLED, PAUSED or REMOVED (removal is permanent)")],
    validate_only: ValidateOnly = False,
) -> str:
    """Enable, pause or remove ads."""
    st = _enum(status, {"ENABLED", "PAUSED", "REMOVED"}, "status")
    cid = format_customer_id(customer_id)
    names = [f"customers/{cid}/adGroupAds/{_id(ad_group_id)}~{_id(a)}" for a in _split(ad_ids)]
    if st == "REMOVED":
        ops = [{"remove": n} for n in names]
    else:
        ops = [_update_op(n, {"status": st}) for n in names]
    data = _mutate(cid, "adGroupAds", ops, validate_only, partial_failure=True)
    return f"{len(_result_names(data))} of {len(names)} ad(s) set to {st}." + _partial_failure_note(data)


@ads_tool
async def update_responsive_search_ad(
    customer_id: CustomerId,
    ad_id: Annotated[str, Field(description="Ad ID of an existing responsive search ad")],
    headlines: Annotated[Optional[str], Field(description="New full set of headlines separated by '|' (3-15, max 30 chars each)")] = None,
    descriptions: Annotated[Optional[str], Field(description="New full set of descriptions separated by '|' (2-4, max 90 chars each)")] = None,
    final_url: Annotated[Optional[str], Field(description="New final URL")] = None,
    path1: Annotated[Optional[str], Field(description="Display URL path 1 (max 15 chars)")] = None,
    path2: Annotated[Optional[str], Field(description="Display URL path 2 (max 15 chars)")] = None,
    validate_only: ValidateOnly = False,
) -> str:
    """
    Edit a responsive search ad in place (keeps its statistics). Headlines and
    descriptions replace the whole existing set, so pass every one you want to keep.
    """
    op = _update_op(_rn(customer_id, "ads", ad_id), {
        "responsive_search_ad.headlines": [{"text": t} for t in _split(headlines, "|")] or None,
        "responsive_search_ad.descriptions": [{"text": t} for t in _split(descriptions, "|")] or None,
        "responsive_search_ad.path1": path1,
        "responsive_search_ad.path2": path2,
        "final_urls": None if final_url is None else [final_url],
    })
    _mutate(customer_id, "ads", [op], validate_only)
    return f"Ad {_id(ad_id)} updated: {op['updateMask']}"


@ads_tool
async def create_negative_keyword_list(
    customer_id: CustomerId,
    name: Annotated[str, Field(description="Name of the shared negative keyword list")],
    keywords: Annotated[str, Field(description="Comma-separated negative keywords")],
    match_type: Annotated[str, Field(description="EXACT, PHRASE or BROAD")] = "PHRASE",
    campaign_ids: Annotated[str, Field(description="Comma-separated campaign IDs to attach the list to (optional)")] = "",
    validate_only: ValidateOnly = False,
) -> str:
    """Create a shared negative keyword list, fill it and optionally attach it to campaigns, in one atomic request."""
    cid = format_customer_id(customer_id)
    mt = _enum(match_type, {"EXACT", "PHRASE", "BROAD"}, "match_type")
    words = _split(keywords)
    if not words:
        raise AdsApiError("No keywords provided.")
    shared = f"customers/{cid}/sharedSets/-1"
    ops: List[dict] = [{"sharedSetOperation": {"create": {"resourceName": shared, "name": name, "type": "NEGATIVE_KEYWORDS"}}}]
    ops += [{"sharedCriterionOperation": {"create": {"sharedSet": shared, "keyword": {"text": w, "matchType": mt}}}}
            for w in words]
    campaigns = _split(campaign_ids)
    ops += [{"campaignSharedSetOperation": {"create": {"campaign": _rn(cid, "campaigns", c), "sharedSet": shared}}}
            for c in campaigns]
    data = _mutate(cid, "googleAds", ops, validate_only)
    return (f"Negative keyword list '{name}' created with {len(words)} keyword(s), attached to {len(campaigns)} campaign(s).\n"
            f"Resource name: {_result_names(data)[0]}")


# ---------------------------------------------------------------------------
# Search terms
# ---------------------------------------------------------------------------

@ads_tool
async def get_search_terms(
    customer_id: CustomerId,
    days: Annotated[int, Field(description="Days to look back")] = 30,
    campaign_id: Annotated[Optional[str], Field(description="Only this campaign")] = None,
    ad_group_id: Annotated[Optional[str], Field(description="Only this ad group")] = None,
    min_clicks: Annotated[int, Field(description="Only terms with at least this many clicks")] = 0,
    min_cost_micros: Annotated[int, Field(description="Only terms that cost at least this much (micros)")] = 0,
    only_not_added: Annotated[bool, Field(description="Only terms that are neither a keyword nor a negative yet")] = False,
    zero_conversions_only: Annotated[bool, Field(description="Only terms without conversions (negative keyword candidates)")] = False,
    order_by: Annotated[str, Field(description="cost, clicks, impressions or conversions")] = "cost",
    limit: Annotated[int, Field(description="Maximum rows")] = 100,
) -> str:
    """
    Search terms report for Search campaigns: what people actually typed, with metrics.
    Status shows whether a term is already ADDED as a keyword, EXCLUDED as a negative, or NONE.
    Feed the result into create_keywords, add_negative_keywords or add_ad_group_negative_keywords.
    """
    metric = {"cost": "metrics.cost_micros", "clicks": "metrics.clicks", "impressions": "metrics.impressions",
              "conversions": "metrics.conversions"}.get(str(order_by).lower())
    if not metric:
        raise AdsApiError("order_by must be cost, clicks, impressions or conversions.")
    where = [_date_filter(days)]
    if campaign_id:
        where.append(f"campaign.id = {_id(campaign_id)}")
    if ad_group_id:
        where.append(f"ad_group.id = {_id(ad_group_id)}")
    if int(min_clicks) > 0:
        where.append(f"metrics.clicks >= {int(min_clicks)}")
    if int(min_cost_micros) > 0:
        where.append(f"metrics.cost_micros >= {int(min_cost_micros)}")
    if only_not_added:
        where.append("search_term_view.status = 'NONE'")
    if zero_conversions_only:
        where.append("metrics.conversions = 0")
    rows = _gaql(customer_id,
                 "SELECT search_term_view.search_term, search_term_view.status, campaign.id, campaign.name, "
                 "ad_group.id, ad_group.name, metrics.impressions, metrics.clicks, metrics.cost_micros, "
                 "metrics.conversions, metrics.conversions_value "
                 f"FROM search_term_view WHERE {' AND '.join(where)} ORDER BY {metric} DESC LIMIT {int(limit)}")
    if not rows:
        return "No search terms found for these filters."
    return _table(
        ["Search term", "Status", "Campaign ID", "Campaign", "Ad group ID", "Ad group", "Impr", "Clicks",
         _cur("Cost", customer_id), "Conv", "Conv value"],
        [[_field(r, "search_term_view.search_term"), _field(r, "search_term_view.status"),
          _field(r, "campaign.id"), _field(r, "campaign.name"), _field(r, "ad_group.id"), _field(r, "ad_group.name"),
          _field(r, "metrics.impressions", 0), _field(r, "metrics.clicks", 0), _money(_field(r, "metrics.cost_micros", 0)),
          _field(r, "metrics.conversions", 0), _field(r, "metrics.conversions_value", 0)]
         for r in rows])


# ---------------------------------------------------------------------------
# Conversions
# ---------------------------------------------------------------------------

CONVERSION_CATEGORIES = {
    "DEFAULT", "PAGE_VIEW", "PURCHASE", "SIGNUP", "DOWNLOAD", "ADD_TO_CART", "BEGIN_CHECKOUT", "SUBSCRIBE_PAID",
    "PHONE_CALL_LEAD", "IMPORTED_LEAD", "SUBMIT_LEAD_FORM", "BOOK_APPOINTMENT", "REQUEST_QUOTE", "GET_DIRECTIONS",
    "OUTBOUND_CLICK", "CONTACT", "ENGAGEMENT", "STORE_VISIT", "STORE_SALE", "QUALIFIED_LEAD", "CONVERTED_LEAD",
}


@ads_tool
async def list_conversion_actions(
    customer_id: CustomerId,
    include_removed: Annotated[bool, Field(description="Also list removed conversion actions")] = False,
) -> str:
    """List conversion actions with ID, type, category, status, counting, default value and whether they are primary."""
    where = "" if include_removed else " WHERE conversion_action.status != 'REMOVED'"
    rows = _gaql(customer_id,
                 "SELECT conversion_action.id, conversion_action.name, conversion_action.type, conversion_action.category, "
                 "conversion_action.status, conversion_action.primary_for_goal, conversion_action.counting_type, "
                 "conversion_action.value_settings.default_value, conversion_action.value_settings.always_use_default_value, "
                 "conversion_action.click_through_lookback_window_days "
                 f"FROM conversion_action{where} ORDER BY conversion_action.name")
    if not rows:
        return "No conversion actions found."
    return _table(
        ["ID", "Name", "Type", "Category", "Status", "Primary", "Counting", "Default value", "Always default", "Lookback days"],
        [[_field(r, "conversion_action.id"), _field(r, "conversion_action.name"), _field(r, "conversion_action.type"),
          _field(r, "conversion_action.category"), _field(r, "conversion_action.status"),
          _field(r, "conversion_action.primary_for_goal", False), _field(r, "conversion_action.counting_type"),
          _field(r, "conversion_action.value_settings.default_value", 0),
          _field(r, "conversion_action.value_settings.always_use_default_value", False),
          _field(r, "conversion_action.click_through_lookback_window_days")]
         for r in rows])


@ads_tool
async def create_conversion_action(
    customer_id: CustomerId,
    name: Annotated[str, Field(description="Conversion action name (must be unique in the account)")],
    category: Annotated[str, Field(description="e.g. PURCHASE, SIGNUP, SUBMIT_LEAD_FORM, DOWNLOAD, CONTACT, PAGE_VIEW, DEFAULT")] = "DEFAULT",
    type: Annotated[str, Field(description="WEBPAGE (website tag), UPLOAD_CLICKS (offline import), UPLOAD_CALLS, CLICK_TO_CALL")] = "WEBPAGE",
    default_value: Annotated[float, Field(description="Default conversion value")] = 0,
    currency_code: Annotated[Optional[str], Field(description="Currency of the default value, e.g. USD (defaults to the account currency)")] = None,
    always_use_default_value: Annotated[bool, Field(description="Ignore values sent by the tag and always use default_value")] = False,
    counting_type: Annotated[str, Field(description="ONE_PER_CLICK or MANY_PER_CLICK")] = "ONE_PER_CLICK",
    click_through_lookback_window_days: Annotated[int, Field(description="Click-through window, 1-90 days")] = 30,
    view_through_lookback_window_days: Annotated[int, Field(description="View-through window, 1-30 days")] = 1,
    primary_for_goal: Annotated[bool, Field(description="Primary actions are used for bidding and the Conversions column")] = True,
    validate_only: ValidateOnly = False,
) -> str:
    """Create a conversion action. Use get_conversion_tag afterwards to get the website tag snippet."""
    body: Dict[str, Any] = {
        "name": name,
        "type": _enum(type, {"WEBPAGE", "UPLOAD_CLICKS", "UPLOAD_CALLS", "CLICK_TO_CALL", "WEBSITE_CALL", "AD_CALL"}, "type"),
        "category": _enum(category, CONVERSION_CATEGORIES, "category"),
        "status": "ENABLED",
        "countingType": _enum(counting_type, {"ONE_PER_CLICK", "MANY_PER_CLICK"}, "counting_type"),
        "primaryForGoal": bool(primary_for_goal),
        "clickThroughLookbackWindowDays": str(int(click_through_lookback_window_days)),
        "viewThroughLookbackWindowDays": str(int(view_through_lookback_window_days)),
        "valueSettings": {"defaultValue": float(default_value), "alwaysUseDefaultValue": bool(always_use_default_value)},
    }
    if currency_code:
        body["valueSettings"]["defaultCurrencyCode"] = currency_code.upper()
    data = _mutate(customer_id, "conversionActions", [{"create": body}], validate_only)
    rn = _result_names(data)[0]
    return f"Conversion action '{name}' created.\nResource name: {rn}\nID: {_id(rn)}\nNext: get_conversion_tag for the tag snippet."


@ads_tool
async def update_conversion_action(
    customer_id: CustomerId,
    conversion_action_id: Annotated[str, Field(description="Conversion action ID")],
    name: Annotated[Optional[str], Field(description="New name")] = None,
    status: Annotated[Optional[str], Field(description="ENABLED, HIDDEN or REMOVED")] = None,
    category: Annotated[Optional[str], Field(description="New category, e.g. PURCHASE, SIGNUP, SUBMIT_LEAD_FORM")] = None,
    default_value: Annotated[Optional[float], Field(description="New default value")] = None,
    currency_code: Annotated[Optional[str], Field(description="Currency of the default value")] = None,
    always_use_default_value: Annotated[Optional[bool], Field(description="Always use the default value")] = None,
    counting_type: Annotated[Optional[str], Field(description="ONE_PER_CLICK or MANY_PER_CLICK")] = None,
    click_through_lookback_window_days: Annotated[Optional[int], Field(description="Click-through window in days")] = None,
    primary_for_goal: Annotated[Optional[bool], Field(description="Primary (true) or secondary (false) action")] = None,
    validate_only: ValidateOnly = False,
) -> str:
    """Change an existing conversion action. Only passed fields change."""
    rn = _rn(customer_id, "conversionActions", conversion_action_id)
    st = _enum(status, {"ENABLED", "HIDDEN", "REMOVED"}, "status")
    if st == "REMOVED":
        ops = [{"remove": rn}]
        mask = "removed"
    else:
        op = _update_op(rn, {
            "name": name,
            "status": st,
            "category": _enum(category, CONVERSION_CATEGORIES, "category"),
            "value_settings.default_value": None if default_value is None else float(default_value),
            "value_settings.default_currency_code": None if currency_code is None else currency_code.upper(),
            "value_settings.always_use_default_value": always_use_default_value,
            "counting_type": _enum(counting_type, {"ONE_PER_CLICK", "MANY_PER_CLICK"}, "counting_type"),
            "click_through_lookback_window_days": None if click_through_lookback_window_days is None
            else str(int(click_through_lookback_window_days)),
            "primary_for_goal": primary_for_goal,
        })
        ops, mask = [op], op["updateMask"]
    _mutate(customer_id, "conversionActions", ops, validate_only)
    return f"Conversion action {_id(conversion_action_id)} updated: {mask}"


@ads_tool
async def get_conversion_tag(
    customer_id: CustomerId,
    conversion_action_id: Annotated[str, Field(description="Conversion action ID")],
) -> str:
    """Return the website tag snippets (global site tag and event snippet) for a conversion action."""
    rows = _gaql(customer_id,
                 "SELECT conversion_action.name, conversion_action.tag_snippets FROM conversion_action "
                 f"WHERE conversion_action.id = {_id(conversion_action_id)}")
    if not rows:
        raise AdsApiError(f"Conversion action {conversion_action_id} not found.")
    ca = rows[0]["conversionAction"]
    snippets = ca.get("tagSnippets", [])
    if not snippets:
        return f"Conversion action '{ca.get('name')}' has no tag snippets (only website conversion actions have them)."
    out = [f"Tag snippets for '{ca.get('name')}':"]
    for s in snippets:
        out.append(f"\n=== type={s.get('type')} format={s.get('pageFormat')} ===")
        out.append("--- Global site tag (every page) ---\n" + s.get("globalSiteTag", ""))
        out.append("--- Event snippet (conversion page) ---\n" + s.get("eventSnippet", ""))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Keyword planning and targeting lookups
# ---------------------------------------------------------------------------

def _planner_targets(language_id: str, geo_target_ids: str) -> dict:
    return {
        "language": f"languageConstants/{_id(language_id, 'language ID')}",
        "geoTargetConstants": [f"geoTargetConstants/{_id(g, 'geo target ID')}" for g in _split(geo_target_ids)],
    }


def _idea_row(text: str, m: dict) -> List[Any]:
    return [text, m.get("avgMonthlySearches", "-"), m.get("competition", "-"), m.get("competitionIndex", "-"),
            _money(m.get("lowTopOfPageBidMicros")), _money(m.get("highTopOfPageBidMicros"))]


def _idea_headers(customer_id: str) -> List[str]:
    return ["Keyword", "Avg monthly searches", "Competition", "Comp. index",
            _cur("Top-of-page bid low", customer_id), _cur("Top-of-page bid high", customer_id)]


@ads_tool
async def generate_keyword_ideas(
    customer_id: CustomerId,
    keywords: Annotated[str, Field(description="Comma-separated seed keywords (give this and/or page_url)")] = "",
    page_url: Annotated[str, Field(description="Page or site URL to derive ideas from")] = "",
    language_id: Annotated[str, Field(description="Language constant ID (1000 = English; see search_languages)")] = "1000",
    geo_target_ids: Annotated[str, Field(description="Comma-separated geo target IDs (2840 = USA; see search_geo_targets)")] = "2840",
    include_search_partners: Annotated[bool, Field(description="Include search partner volume")] = False,
    limit: Annotated[int, Field(description="Maximum ideas to return")] = 50,
) -> str:
    """Keyword Planner ideas: new keyword suggestions with search volume, competition and bid range."""
    cid = format_customer_id(customer_id)
    seeds = _split(keywords)
    if seeds and page_url:
        seed = {"keywordAndUrlSeed": {"url": page_url, "keywords": seeds}}
    elif seeds:
        seed = {"keywordSeed": {"keywords": seeds}}
    elif page_url:
        seed = {"urlSeed": {"url": page_url}}
    else:
        raise AdsApiError("Provide keywords and/or page_url.")
    data = _api_post(f"customers/{cid}:generateKeywordIdeas", {
        **_planner_targets(language_id, geo_target_ids), **seed,
        "keywordPlanNetwork": "GOOGLE_SEARCH_AND_PARTNERS" if include_search_partners else "GOOGLE_SEARCH",
        "pageSize": max(1, min(int(limit), 1000)),
    })
    results = data.get("results", [])[:int(limit)]
    if not results:
        return "No keyword ideas returned."
    return _table(_idea_headers(cid), [_idea_row(r.get("text", ""), r.get("keywordIdeaMetrics", {})) for r in results])


@ads_tool
async def get_keyword_historical_metrics(
    customer_id: CustomerId,
    keywords: Annotated[str, Field(description="Comma-separated keywords to look up")],
    language_id: Annotated[str, Field(description="Language constant ID (1000 = English)")] = "1000",
    geo_target_ids: Annotated[str, Field(description="Comma-separated geo target IDs (2840 = USA)")] = "2840",
    include_search_partners: Annotated[bool, Field(description="Include search partner volume")] = False,
) -> str:
    """Search volume, competition and bid range for an exact list of keywords (no new suggestions)."""
    cid = format_customer_id(customer_id)
    words = _split(keywords)
    if not words:
        raise AdsApiError("No keywords provided.")
    data = _api_post(f"customers/{cid}:generateKeywordHistoricalMetrics", {
        **_planner_targets(language_id, geo_target_ids), "keywords": words,
        "keywordPlanNetwork": "GOOGLE_SEARCH_AND_PARTNERS" if include_search_partners else "GOOGLE_SEARCH",
    })
    results = data.get("results", [])
    if not results:
        return "No metrics returned."
    return _table(_idea_headers(cid), [_idea_row(r.get("text", ""), r.get("keywordMetrics", {})) for r in results])


@ads_tool
async def search_geo_targets(
    query: Annotated[str, Field(description="Comma-separated location names, e.g. 'Kyiv, Berlin, California'")],
    locale: Annotated[str, Field(description="Language of the names, e.g. en, uk, de")] = "en",
    country_code: Annotated[str, Field(description="Optional 2-letter country code to narrow the search")] = "",
) -> str:
    """Find geo target IDs by name (cities, regions, countries) for targeting and keyword planning tools."""
    payload: Dict[str, Any] = {"locale": locale, "locationNames": {"names": _split(query)}}
    if country_code:
        payload["countryCode"] = country_code.upper()
    data = _api_post("geoTargetConstants:suggest", payload)
    items = data.get("geoTargetConstantSuggestions", [])
    if not items:
        return "No locations found."
    return _table(
        ["ID", "Name", "Type", "Country", "Canonical name", "Searched for"],
        [[g.get("id", ""), g.get("name", ""), g.get("targetType", ""), g.get("countryCode", ""),
          g.get("canonicalName", ""), s.get("searchTerm", "")]
         for s in items for g in [s.get("geoTargetConstant", {})]])


@ads_tool
async def search_languages(
    customer_id: CustomerId,
    query: Annotated[str, Field(description="Part of a language name or its code, e.g. 'ukr' or 'de'; empty lists all")] = "",
) -> str:
    """Find language constant IDs for targeting and keyword planning tools."""
    rows = _gaql(customer_id,
                 "SELECT language_constant.id, language_constant.code, language_constant.name "
                 "FROM language_constant WHERE language_constant.targetable = TRUE ORDER BY language_constant.name")
    q = query.strip().lower()
    rows = [r for r in rows if not q or q in _field(r, "language_constant.name").lower()
            or q == _field(r, "language_constant.code").lower()]
    if not rows:
        return "No languages found."
    return _table(["ID", "Code", "Name"],
                  [[_field(r, "language_constant.id"), _field(r, "language_constant.code"), _field(r, "language_constant.name")]
                   for r in rows])


@ads_tool
async def forecast_keywords(
    customer_id: CustomerId,
    keywords: Annotated[str, Field(description="Comma-separated keywords to forecast")],
    max_cpc_bid_micros: Annotated[int, Field(description="Max CPC bid in micros used for the forecast")],
    match_type: Annotated[str, Field(description="EXACT, PHRASE or BROAD")] = "BROAD",
    days: Annotated[int, Field(description="Forecast period length in days, starting tomorrow")] = 30,
    language_id: Annotated[str, Field(description="Language constant ID (1000 = English)")] = "1000",
    geo_target_ids: Annotated[str, Field(description="Comma-separated geo target IDs (2840 = USA)")] = "2840",
    daily_budget_micros: Annotated[Optional[int], Field(description="Optional daily budget cap in micros")] = None,
) -> str:
    """Keyword Planner forecast: expected clicks, average CPC and cost for a set of keywords at a given bid."""
    cid = format_customer_id(customer_id)
    mt = _enum(match_type, {"EXACT", "PHRASE", "BROAD"}, "match_type")
    words = _split(keywords)
    if not words:
        raise AdsApiError("No keywords provided.")
    start = datetime.now().date() + timedelta(days=1)
    end = start + timedelta(days=max(1, int(days)) - 1)
    manual: Dict[str, Any] = {"maxCpcBidMicros": str(int(max_cpc_bid_micros))}
    if daily_budget_micros:
        manual["dailyBudgetMicros"] = str(int(daily_budget_micros))
    data = _api_post(f"customers/{cid}:generateKeywordForecastMetrics", {
        "forecastPeriod": {"startDate": f"{start:%Y-%m-%d}", "endDate": f"{end:%Y-%m-%d}"},
        "campaign": {
            "languageConstants": [f"languageConstants/{_id(language_id, 'language ID')}"],
            "geoTargetConstants": [f"geoTargetConstants/{_id(g, 'geo target ID')}" for g in _split(geo_target_ids)],
            "biddingStrategy": {"manualCpcBiddingStrategy": manual},
            "adGroups": [{"keywords": [{"text": w, "matchType": mt} for w in words]}],
        },
    })
    m = data.get("campaignForecastMetrics", {})
    if not m:
        return "No forecast returned."
    code = _currency(cid)
    unit = f" {code}" if code else ""
    return (f"Forecast for {len(words)} keyword(s), {mt}, {start} to {end}, "
            f"at max CPC {_money(max_cpc_bid_micros)}{unit}:\n"
            f"Clicks: {_num(m.get('clicks'))}\n"
            f"Average CPC: {_money(m.get('averageCpcMicros'))}{unit}\n"
            f"Cost: {_money(m.get('costMicros'))}{unit}"
            + (f"\nConversions: {_num(m.get('conversions'))}" if m.get("conversions") is not None else ""))


# ---------------------------------------------------------------------------
# Assets (extensions) at account, campaign or ad group level
# ---------------------------------------------------------------------------

MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif")
IMAGE_SIGNATURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")
MAX_IMAGE_REDIRECTS = 3

# Local image files are off unless this names a directory; only files inside it can be uploaded.
GOOGLE_ADS_IMAGE_DIR = os.environ.get("GOOGLE_ADS_IMAGE_DIR", "").strip()


def _require_public_ip(address: str, host: str) -> None:
    ip = ipaddress.ip_address(address.split("%")[0])
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if not ip.is_global:
        raise AdsApiError(f"Image host {host} resolves to a non-public address; refusing to fetch it.")


def _check_public_url(url: str) -> str:
    """
    Reject URLs that are not https or whose host resolves to a non-public address.
    Tool arguments can be influenced by untrusted text, so image URLs must not be
    able to reach loopback, private-network or cloud-metadata endpoints.
    Returns the hostname.
    """
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise AdsApiError(f"Image URL must be a public https:// URL: {url}")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise AdsApiError(f"Cannot resolve image host: {parsed.hostname}")
    for info in infos:
        _require_public_ip(info[4][0], parsed.hostname)
    return parsed.hostname


def _connected_peer(resp) -> Optional[str]:
    """IP address the response's socket is actually connected to, if it can be determined."""
    for attr in ("_connection", "connection"):
        sock = getattr(getattr(resp.raw, attr, None), "sock", None)
        if sock is not None:
            try:
                return sock.getpeername()[0]
            except OSError:
                return None
    return None


def _download_image(url: str) -> bytes:
    """Download an image, validating every redirect hop and capping the size."""
    session = requests.Session()
    session.trust_env = False  # no proxies: the peer check below must see the real server
    try:
        for _ in range(MAX_IMAGE_REDIRECTS + 1):
            host = _check_public_url(url)
            # identity: a compressed body could expand far past the size cap.
            with session.get(url, timeout=30, allow_redirects=False, stream=True,
                             headers={"Accept-Encoding": "identity"}) as resp:
                if resp.is_redirect or resp.is_permanent_redirect:
                    # Nothing is read from a redirect, and its target is validated on the
                    # next pass. (A body-less redirect has also already released its socket.)
                    location = resp.headers.get("Location")
                    if not location:
                        raise AdsApiError(f"Image URL {url} redirected without a Location header.")
                    url = urllib.parse.urljoin(url, location)
                    continue
                # The name was resolved again to connect, and may now point elsewhere
                # (DNS rebinding), so verify the address actually connected to. Fail closed.
                peer = _connected_peer(resp)
                if peer is None:
                    raise AdsApiError(f"Could not verify the server address for {url}; refusing to read it.")
                _require_public_ip(peer, host)
                if resp.status_code != 200:
                    raise AdsApiError(f"Could not download image {url}: HTTP {resp.status_code}")
                if resp.headers.get("Content-Encoding", "identity").strip().lower() not in ("", "identity"):
                    raise AdsApiError(f"Image {url} was sent compressed; refusing to decode it.")
                length = resp.headers.get("Content-Length", "")
                if length.isdigit() and int(length) > MAX_IMAGE_BYTES:
                    raise AdsApiError(f"Image {url} is larger than 5 MB.")
                chunks, total = [], 0
                while True:
                    chunk = resp.raw.read(64 * 1024, decode_content=False)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_IMAGE_BYTES:
                        raise AdsApiError(f"Image {url} is larger than 5 MB.")
                    chunks.append(chunk)
                return b"".join(chunks)
        raise AdsApiError("Image URL redirected too many times.")
    finally:
        session.close()


def _read_local_image(source: str) -> bytes:
    """Read an image file, only from inside GOOGLE_ADS_IMAGE_DIR."""
    if not GOOGLE_ADS_IMAGE_DIR:
        raise AdsApiError(
            "Local image files are disabled. Pass a public https:// URL, or set GOOGLE_ADS_IMAGE_DIR "
            "to a folder and put the image there.")
    # Everything up to resolve() is string work only. Touching a UNC path such as
    # \\host\share makes Windows authenticate to that host and leak NTLM credentials.
    if re.match(r"^[\\/]{2}", source):
        raise AdsApiError("Network (UNC) paths are not allowed for images.")
    base = Path(GOOGLE_ADS_IMAGE_DIR).expanduser().resolve()
    joined = os.path.normpath(os.path.join(str(base), source))
    try:
        inside = os.path.normcase(os.path.commonpath([str(base), joined])) == os.path.normcase(str(base))
    except ValueError:  # different drives
        inside = False
    if not inside:
        raise AdsApiError(f"Image file must be inside GOOGLE_ADS_IMAGE_DIR ({base}).")
    if os.path.splitext(joined)[1].lower() not in IMAGE_EXTENSIONS:
        raise AdsApiError(f"Image file must be one of: {', '.join(IMAGE_EXTENSIONS)}")
    # resolve() follows symlinks, so a link pointing outside the folder is rejected too.
    path = Path(joined).resolve()
    if base != path and base not in path.parents:
        raise AdsApiError(f"Image file must be inside GOOGLE_ADS_IMAGE_DIR ({base}).")
    if not path.is_file():
        raise AdsApiError(f"Image file not found: {source}")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise AdsApiError(f"Image {source} is larger than 5 MB.")
    return path.read_bytes()


def _load_image(source: str) -> str:
    """Fetch an image from a public https URL or the configured image folder; return it base64-encoded."""
    source = source.strip()
    raw = _download_image(source) if re.match(r"^[a-z][a-z0-9+.\-]*://", source, re.I) else _read_local_image(source)
    if not raw:
        raise AdsApiError(f"Image {source} is empty.")
    if len(raw) > MAX_IMAGE_BYTES:
        raise AdsApiError(f"Image {source} is larger than 5 MB.")
    if not raw.startswith(IMAGE_SIGNATURES):
        raise AdsApiError(f"{source} is not a PNG, JPEG or GIF image.")
    return base64.b64encode(raw).decode("ascii")


class _TempIds:
    """Hands out temporary negative IDs for resources created inside one googleAds:mutate request."""
    def __init__(self, customer_id: str):
        self.cid = format_customer_id(customer_id)
        self.n = 0
        self.images: Dict[str, str] = {}  # image data -> temp resource name, to reuse one upload

    def new(self, collection: str) -> str:
        self.n -= 1
        return f"customers/{self.cid}/{collection}/{self.n}"


def _image_refs(tmp: _TempIds, sources: str, label: str) -> tuple:
    """
    Resolve a '|' or comma separated list of images. Each entry is an existing asset ID /
    resource name, or a public https URL / file in GOOGLE_ADS_IMAGE_DIR that becomes a new image asset.
    Returns (create_operations, asset_resource_names).
    """
    ops, names = [], []
    entries = _split(sources, "|") if "|" in (sources or "") else _split(sources)
    for i, src in enumerate(entries):
        if src.startswith("customers/") or src.isdigit():
            names.append(_rn(tmp.cid, "assets", src))
            continue
        data = _load_image(src)
        # The same picture may be listed in several roles (e.g. square image and logo);
        # the API rejects two creates of identical content in one request.
        if data not in tmp.images:
            tmp.images[data] = tmp.new("assets")
            ops.append({"assetOperation": {"create": {
                "resourceName": tmp.images[data], "type": "IMAGE",
                "name": f"{label} {datetime.now():%Y-%m-%d %H:%M:%S} #{i + 1}",
                "imageAsset": {"data": data},
            }}})
        names.append(tmp.images[data])
    return ops, names


def _text_asset_ops(tmp: _TempIds, texts: List[str]) -> tuple:
    ops, names = [], []
    for t in texts:
        rn = tmp.new("assets")
        ops.append({"assetOperation": {"create": {"resourceName": rn, "textAsset": {"text": t}}}})
        names.append(rn)
    return ops, names


def _asset_link_op(customer_id: str, level: str, target_id: Optional[str], asset_rn: str, field_type: str) -> dict:
    """Operation linking an asset to the account, a campaign or an ad group."""
    level = _enum(level, {"ACCOUNT", "CAMPAIGN", "AD_GROUP"}, "level")
    if level == "ACCOUNT":
        return {"customerAssetOperation": {"create": {"asset": asset_rn, "fieldType": field_type}}}
    if not target_id:
        raise AdsApiError(f"target_id is required when level is {level}.")
    if level == "CAMPAIGN":
        return {"campaignAssetOperation": {"create": {
            "asset": asset_rn, "campaign": _rn(customer_id, "campaigns", target_id), "fieldType": field_type}}}
    return {"adGroupAssetOperation": {"create": {
        "asset": asset_rn, "adGroup": _rn(customer_id, "adGroups", target_id), "fieldType": field_type}}}


def _create_and_link(customer_id: str, asset_body: dict, field_type: str, level: str,
                     target_id: Optional[str], validate_only: bool, what: str) -> str:
    tmp = _TempIds(customer_id)
    rn = tmp.new("assets")
    ops = [{"assetOperation": {"create": {"resourceName": rn, **asset_body}}},
           _asset_link_op(tmp.cid, level, target_id, rn, field_type)]
    data = _mutate(tmp.cid, "googleAds", ops, validate_only)
    names = _result_names(data)
    where = "the account" if level.upper() == "ACCOUNT" else f"{level.lower().replace('_', ' ')} {target_id}"
    return f"{what} created and linked to {where}.\nAsset: {names[0]}\nLink: {names[1]}"


LevelParam = Annotated[str, Field(description="Where to attach: account, campaign or ad_group")]
TargetParam = Annotated[Optional[str], Field(description="Campaign ID or ad group ID (not needed for account level)")]


@ads_tool
async def upload_image_asset(
    customer_id: CustomerId,
    image: Annotated[str, Field(description="Public https:// image URL, or a .png/.jpg/.gif file inside GOOGLE_ADS_IMAGE_DIR; max 5 MB")],
    name: Annotated[str, Field(description="Asset name shown in the asset library")] = "",
    validate_only: ValidateOnly = False,
) -> str:
    """
    Upload an image into the asset library without linking it anywhere. The returned asset ID
    can be reused in Performance Max, Display and Demand Gen tools and in add_image_extension.
    """
    body: Dict[str, Any] = {"type": "IMAGE", "imageAsset": {"data": _load_image(image)}}
    body["name"] = name or f"Image {datetime.now():%Y-%m-%d %H:%M:%S}"
    data = _mutate(customer_id, "assets", [{"create": body}], validate_only)
    rn = _result_names(data)[0]
    return f"Image asset uploaded.\nResource name: {rn}\nAsset ID: {_id(rn)}"


@ads_tool
async def add_image_extension(
    customer_id: CustomerId,
    image: Annotated[str, Field(description="Existing image asset ID, a public https:// image URL, or a file inside GOOGLE_ADS_IMAGE_DIR (square 1:1 or landscape 1.91:1)")],
    level: LevelParam = "campaign",
    target_id: TargetParam = None,
    validate_only: ValidateOnly = False,
) -> str:
    """Attach an image extension (image asset shown with search ads) to a campaign or ad group."""
    tmp = _TempIds(customer_id)
    ops, names = _image_refs(tmp, image, "Image extension")
    if len(names) != 1:
        raise AdsApiError("Provide exactly one image.")
    ops.append(_asset_link_op(tmp.cid, level, target_id, names[0], "AD_IMAGE"))
    data = _mutate(tmp.cid, "googleAds", ops, validate_only)
    return f"Image extension linked.\n" + "\n".join(_result_names(data))


@ads_tool
async def add_structured_snippet_asset(
    customer_id: CustomerId,
    header: Annotated[str, Field(description="Predefined header in the campaign language, e.g. Brands, Services, Types, Courses, Models, Destinations, Styles, Amenities")],
    values: Annotated[str, Field(description="Comma-separated values, 3-10 items, max 25 chars each")],
    level: LevelParam = "campaign",
    target_id: TargetParam = None,
    validate_only: ValidateOnly = False,
) -> str:
    """Create a structured snippet extension and attach it to the account, a campaign or an ad group."""
    return _create_and_link(customer_id, {"structuredSnippetAsset": {"header": header, "values": _split(values)}},
                            "STRUCTURED_SNIPPET", level, target_id, validate_only, "Structured snippet")


@ads_tool
async def add_call_asset(
    customer_id: CustomerId,
    phone_number: Annotated[str, Field(description="Phone number, e.g. +380441234567 or a national number")],
    country_code: Annotated[str, Field(description="2-letter country code of the number, e.g. UA, US")],
    level: LevelParam = "campaign",
    target_id: TargetParam = None,
    validate_only: ValidateOnly = False,
) -> str:
    """Create a call extension (phone number) and attach it to the account, a campaign or an ad group."""
    return _create_and_link(customer_id, {"callAsset": {"phoneNumber": phone_number, "countryCode": country_code.upper()}},
                            "CALL", level, target_id, validate_only, "Call asset")


@ads_tool
async def add_price_asset(
    customer_id: CustomerId,
    offerings_json: Annotated[str, Field(description=(
        'JSON array of 3-8 offerings. Each: {"header": "Basic", "description": "For starters", "price_micros": 9000000, '
        '"currency_code": "USD", "final_url": "https://example.com/basic", "unit": "PER_MONTH"}. unit is optional '
        '(PER_HOUR, PER_DAY, PER_WEEK, PER_MONTH, PER_YEAR, PER_NIGHT).'))],
    type: Annotated[str, Field(description="BRANDS, EVENTS, LOCATIONS, NEIGHBORHOODS, PRODUCT_CATEGORIES, PRODUCT_TIERS, SERVICES, SERVICE_CATEGORIES or SERVICE_TIERS")] = "SERVICES",
    language_code: Annotated[str, Field(description="Language of the texts, e.g. en, uk, de")] = "en",
    price_qualifier: Annotated[str, Field(description="Optional: FROM, UP_TO or AVERAGE")] = "",
    level: LevelParam = "campaign",
    target_id: TargetParam = None,
    validate_only: ValidateOnly = False,
) -> str:
    """Create a price extension (a list of products or services with prices) and attach it."""
    try:
        items = json.loads(offerings_json)
    except ValueError as e:
        raise AdsApiError(f"offerings_json is not valid JSON: {e}")
    if not isinstance(items, list) or not items:
        raise AdsApiError("offerings_json must be a non-empty JSON array.")
    offerings = []
    for i, it in enumerate(items):
        missing = [k for k in ("header", "description", "price_micros", "currency_code", "final_url") if it.get(k) in (None, "")]
        if missing:
            raise AdsApiError(f"Offering {i} is missing: {', '.join(missing)}")
        o = {"header": it["header"], "description": it["description"], "finalUrl": it["final_url"],
             "price": {"amountMicros": str(int(it["price_micros"])), "currencyCode": str(it["currency_code"]).upper()}}
        if it.get("unit"):
            o["unit"] = str(it["unit"]).upper()
        offerings.append(o)
    asset: Dict[str, Any] = {"type": _enum(type, {
        "BRANDS", "EVENTS", "LOCATIONS", "NEIGHBORHOODS", "PRODUCT_CATEGORIES", "PRODUCT_TIERS", "SERVICES",
        "SERVICE_CATEGORIES", "SERVICE_TIERS"}, "type"), "languageCode": language_code, "priceOfferings": offerings}
    if price_qualifier:
        asset["priceQualifier"] = _enum(price_qualifier, {"FROM", "UP_TO", "AVERAGE"}, "price_qualifier")
    return _create_and_link(customer_id, {"priceAsset": asset}, "PRICE", level, target_id, validate_only, "Price asset")


@ads_tool
async def add_promotion_asset(
    customer_id: CustomerId,
    promotion_target: Annotated[str, Field(description="What is promoted, max 20 chars, e.g. 'Annual plan'")],
    final_url: Annotated[str, Field(description="Landing page URL")],
    percent_off: Annotated[Optional[float], Field(description="Discount in percent, e.g. 20 (give this or money_off_micros)")] = None,
    money_off_micros: Annotated[Optional[int], Field(description="Discount amount in micros (give this or percent_off)")] = None,
    currency_code: Annotated[str, Field(description="Currency for money_off_micros / orders_over_micros, e.g. USD")] = "",
    promotion_code: Annotated[str, Field(description="Optional promo code shown in the ad, max 15 chars")] = "",
    orders_over_micros: Annotated[Optional[int], Field(description="Optional minimum order amount in micros")] = None,
    occasion: Annotated[str, Field(description="Optional occasion, e.g. BLACK_FRIDAY, CYBER_MONDAY, CHRISTMAS, NEW_YEARS, BACK_TO_SCHOOL")] = "",
    start_date: Annotated[str, Field(description="Optional promotion start, YYYY-MM-DD")] = "",
    end_date: Annotated[str, Field(description="Optional promotion end, YYYY-MM-DD")] = "",
    language_code: Annotated[str, Field(description="Language of the texts, e.g. en, uk")] = "en",
    level: LevelParam = "campaign",
    target_id: TargetParam = None,
    validate_only: ValidateOnly = False,
) -> str:
    """Create a promotion extension (percent or money off) and attach it to the account, a campaign or an ad group."""
    if (percent_off is None) == (money_off_micros is None):
        raise AdsApiError("Provide exactly one of percent_off or money_off_micros.")
    if (money_off_micros is not None or orders_over_micros is not None) and not currency_code:
        raise AdsApiError("currency_code is required with money_off_micros or orders_over_micros.")
    promo: Dict[str, Any] = {"promotionTarget": promotion_target, "languageCode": language_code}
    if percent_off is not None:
        promo["percentOff"] = str(int(round(float(percent_off) * 10_000)))
    else:
        promo["moneyAmountOff"] = {"amountMicros": str(int(money_off_micros)), "currencyCode": currency_code.upper()}
    if promotion_code and orders_over_micros is not None:
        raise AdsApiError("Use either promotion_code or orders_over_micros, not both.")
    if promotion_code:
        promo["promotionCode"] = promotion_code
    if orders_over_micros is not None:
        promo["ordersOverAmount"] = {"amountMicros": str(int(orders_over_micros)), "currencyCode": currency_code.upper()}
    if occasion:
        promo["occasion"] = occasion.strip().upper()
    if start_date:
        promo["startDate"] = start_date
    if end_date:
        promo["endDate"] = end_date
    return _create_and_link(customer_id, {"finalUrls": [final_url], "promotionAsset": promo},
                            "PROMOTION", level, target_id, validate_only, "Promotion asset")


@ads_tool
async def list_linked_assets(
    customer_id: CustomerId,
    level: LevelParam = "campaign",
    target_id: Annotated[Optional[str], Field(description="Only this campaign / ad group (optional)")] = None,
    field_type: Annotated[str, Field(description="Optional filter: SITELINK, CALLOUT, STRUCTURED_SNIPPET, CALL, PRICE, PROMOTION, AD_IMAGE, ...")] = "",
) -> str:
    """List assets (extensions) attached to the account, campaigns or ad groups, with the link resource names needed by remove_asset_link."""
    lvl = _enum(level, {"ACCOUNT", "CAMPAIGN", "AD_GROUP"}, "level")
    res = {"ACCOUNT": "customer_asset", "CAMPAIGN": "campaign_asset", "AD_GROUP": "ad_group_asset"}[lvl]
    owner = {"ACCOUNT": [], "CAMPAIGN": ["campaign.id", "campaign.name"], "AD_GROUP": ["ad_group.id", "ad_group.name"]}[lvl]
    where = [f"{res}.status != 'REMOVED'"]
    if target_id and lvl == "CAMPAIGN":
        where.append(f"campaign.id = {_id(target_id)}")
    if target_id and lvl == "AD_GROUP":
        where.append(f"ad_group.id = {_id(target_id)}")
    if field_type:
        where.append(f"{res}.field_type = '{_gaql_str(field_type.strip().upper())}'")
    select = owner + [f"{res}.resource_name", f"{res}.field_type", f"{res}.status", "asset.id", "asset.name", "asset.type",
                      "asset.sitelink_asset.link_text", "asset.callout_asset.callout_text",
                      "asset.structured_snippet_asset.header", "asset.call_asset.phone_number",
                      "asset.promotion_asset.promotion_target"]
    rows = _gaql(customer_id, f"SELECT {', '.join(select)} FROM {res} WHERE {' AND '.join(where)}")
    if not rows:
        return "No linked assets found."

    def summary(r):
        for p in ("asset.sitelink_asset.link_text", "asset.callout_asset.callout_text", "asset.structured_snippet_asset.header",
                  "asset.call_asset.phone_number", "asset.promotion_asset.promotion_target", "asset.name"):
            v = _field(r, p)
            if v:
                return v
        return ""

    return _table(
        [h for h in (["Owner ID", "Owner"] if owner else [])] + ["Field type", "Status", "Asset ID", "Asset type", "Content", "Link resource name"],
        [([_field(r, owner[0]), _field(r, owner[1])] if owner else [])
         + [_field(r, f"{res}.field_type"), _field(r, f"{res}.status"), _field(r, "asset.id"), _field(r, "asset.type"),
            summary(r), _field(r, f"{res}.resource_name")]
         for r in rows])


@ads_tool
async def remove_asset_link(
    customer_id: CustomerId,
    link_resource_names: Annotated[str, Field(description="Comma-separated link resource names from list_linked_assets (customers/.../campaignAssets/..., adGroupAssets/... or customerAssets/...)")],
    validate_only: ValidateOnly = False,
) -> str:
    """Detach assets (extensions) from the account, a campaign or an ad group. The assets themselves stay in the library."""
    kinds = {"campaignAssets": "campaignAssetOperation", "adGroupAssets": "adGroupAssetOperation",
             "customerAssets": "customerAssetOperation"}
    ops = []
    for name in _split(link_resource_names):
        m = re.fullmatch(r"customers/\d+/(campaignAssets|adGroupAssets|customerAssets)/[\w~]+", name)
        if not m:
            raise AdsApiError(f"Not an asset link resource name: {name}")
        ops.append({kinds[m.group(1)]: {"remove": name}})
    data = _mutate(customer_id, "googleAds", ops, validate_only)
    return f"Removed {len(_result_names(data))} asset link(s)."


# ---------------------------------------------------------------------------
# Performance Max, Display and Demand Gen
# ---------------------------------------------------------------------------

EU_POLITICAL = "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING"


def _bidding(strategy: str, target_cpa_micros: Optional[int], target_roas: Optional[float], allowed: set) -> dict:
    s = _enum(strategy, allowed, "bidding_strategy")
    if s == "MAXIMIZE_CONVERSIONS":
        return {"maximizeConversions": {"targetCpaMicros": str(int(target_cpa_micros))} if target_cpa_micros else {}}
    if s == "MAXIMIZE_CONVERSION_VALUE":
        return {"maximizeConversionValue": {"targetRoas": float(target_roas)} if target_roas else {}}
    if s == "MAXIMIZE_CLICKS":
        return {"targetSpend": {}}
    if s == "TARGET_CPA":
        if not target_cpa_micros:
            raise AdsApiError("target_cpa_micros is required for TARGET_CPA.")
        return {"targetCpa": {"targetCpaMicros": str(int(target_cpa_micros))}}
    return {"manualCpc": {}}


def _targeting_ops(operation: str, owner_key: str, owner_rn: str, geo_target_ids: str, language_ids: str) -> List[dict]:
    """Location and language criteria for a campaign ('campaignCriterionOperation') or ad group."""
    ops = []
    for g in _split(geo_target_ids):
        ops.append({operation: {"create": {
            owner_key: owner_rn, "location": {"geoTargetConstant": f"geoTargetConstants/{_id(g, 'geo target ID')}"}}}})
    for lang in _split(language_ids):
        ops.append({operation: {"create": {
            owner_key: owner_rn, "language": {"languageConstant": f"languageConstants/{_id(lang, 'language ID')}"}}}})
    return ops


def _campaign_shell(tmp: _TempIds, name: str, channel: str, daily_budget_micros: int, bidding: dict,
                    geo_target_ids: str, language_ids: str, shared_budget: bool = False, extra: Optional[dict] = None) -> tuple:
    """Operations for budget + PAUSED campaign + geo/language criteria. Returns (ops, campaign_rn)."""
    if int(daily_budget_micros) <= 0:
        raise AdsApiError("daily_budget_micros must be positive.")
    budget = tmp.new("campaignBudgets")
    campaign = tmp.new("campaigns")
    ops = [
        {"campaignBudgetOperation": {"create": {
            "resourceName": budget, "name": f"{name} budget {datetime.now():%Y-%m-%d %H:%M:%S}",
            "amountMicros": str(int(daily_budget_micros)), "deliveryMethod": "STANDARD",
            "explicitlyShared": shared_budget}}},
        {"campaignOperation": {"create": {
            "resourceName": campaign, "name": name, "status": "PAUSED", "advertisingChannelType": channel,
            "campaignBudget": budget, "containsEuPoliticalAdvertising": EU_POLITICAL, **bidding, **(extra or {})}}},
    ]
    ops += _targeting_ops("campaignCriterionOperation", "campaign", campaign, geo_target_ids, language_ids)
    return ops, campaign


def _created_summary(data: dict, title: str) -> str:
    names = _result_names(data)
    keep = [n for n in names if re.search(r"/(campaigns|campaignBudgets|adGroups|assetGroups|adGroupAds)/", n)]
    return (f"{title} (status: PAUSED — review it, then enable with update_campaign_status).\n"
            + "\n".join(keep) + f"\n{len(names)} resources created in total.")


GeoParam = Annotated[str, Field(description="Comma-separated geo target IDs to target (2840 = USA; see search_geo_targets). Empty = all locations")]
LangParam = Annotated[str, Field(description="Comma-separated language IDs (1000 = English; see search_languages). Empty = all languages")]
ImagesHelp = ("'|'-separated list; each entry is an existing image asset ID, a public https:// image URL, "
              "or a file inside GOOGLE_ADS_IMAGE_DIR")


@ads_tool
async def create_performance_max_campaign(
    customer_id: CustomerId,
    name: Annotated[str, Field(description="Campaign name")],
    daily_budget_micros: Annotated[int, Field(description="Daily budget in micros")],
    final_url: Annotated[str, Field(description="Landing page URL")],
    business_name: Annotated[str, Field(description="Business name, max 25 chars")],
    headlines: Annotated[str, Field(description="3-15 headlines separated by '|', max 30 chars each")],
    long_headlines: Annotated[str, Field(description="1-5 long headlines separated by '|', max 90 chars each")],
    descriptions: Annotated[str, Field(description="2-5 descriptions separated by '|', max 90 chars each; at least one of max 60 chars")],
    marketing_images: Annotated[str, Field(description="Landscape 1.91:1 images (min 600x314), 1-20. " + ImagesHelp)],
    square_marketing_images: Annotated[str, Field(description="Square 1:1 images (min 300x300), 1-20. " + ImagesHelp)],
    logo_images: Annotated[str, Field(description="Square 1:1 logos (min 128x128), 1-5. " + ImagesHelp)],
    bidding_strategy: Annotated[str, Field(description="MAXIMIZE_CONVERSIONS or MAXIMIZE_CONVERSION_VALUE")] = "MAXIMIZE_CONVERSIONS",
    target_cpa_micros: Annotated[Optional[int], Field(description="Optional target CPA in micros (with MAXIMIZE_CONVERSIONS)")] = None,
    target_roas: Annotated[Optional[float], Field(description="Optional target ROAS, e.g. 3.5 = 350% (with MAXIMIZE_CONVERSION_VALUE)")] = None,
    geo_target_ids: GeoParam = "",
    language_ids: LangParam = "",
    asset_group_name: Annotated[str, Field(description="Asset group name")] = "Asset group 1",
    validate_only: ValidateOnly = False,
) -> str:
    """
    Create a complete Performance Max campaign in one atomic request: budget, campaign,
    location/language targeting, one asset group and all its text and image assets.
    The campaign is created PAUSED. Either everything is created or nothing is.
    """
    tmp = _TempIds(customer_id)
    bidding = _bidding(bidding_strategy, target_cpa_micros, target_roas, {"MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE"})
    ops, campaign = _campaign_shell(tmp, name, "PERFORMANCE_MAX", daily_budget_micros, bidding, geo_target_ids, language_ids,
                                    extra={"brandGuidelinesEnabled": False})
    linked: List[tuple] = []
    for texts, field_type in ((_split(headlines, "|"), "HEADLINE"), (_split(long_headlines, "|"), "LONG_HEADLINE"),
                              (_split(descriptions, "|"), "DESCRIPTION"), ([business_name], "BUSINESS_NAME")):
        t_ops, t_names = _text_asset_ops(tmp, texts)
        ops += t_ops
        linked += [(n, field_type) for n in t_names]
    for sources, field_type, label in ((marketing_images, "MARKETING_IMAGE", "PMax landscape"),
                                       (square_marketing_images, "SQUARE_MARKETING_IMAGE", "PMax square"),
                                       (logo_images, "LOGO", "PMax logo")):
        i_ops, i_names = _image_refs(tmp, sources, label)
        if not i_names:
            raise AdsApiError(f"At least one {field_type} image is required.")
        ops += i_ops
        linked += [(n, field_type) for n in i_names]
    group = tmp.new("assetGroups")
    ops.append({"assetGroupOperation": {"create": {
        "resourceName": group, "name": asset_group_name, "campaign": campaign,
        "finalUrls": [final_url], "status": "PAUSED"}}})
    ops += [{"assetGroupAssetOperation": {"create": {"assetGroup": group, "asset": a, "fieldType": ft}}} for a, ft in linked]
    data = _mutate(tmp.cid, "googleAds", ops, validate_only)
    return _created_summary(data, f"Performance Max campaign '{name}' created")


def _campaign_with_ad_group(customer_id: str, name: str, channel: str, daily_budget_micros: int, bidding: dict,
                            geo_target_ids: str, language_ids: str, ad_group_name: str, ad_group_extra: dict,
                            shared_budget: bool, validate_only: bool, title: str) -> str:
    tmp = _TempIds(customer_id)
    # Demand Gen takes location and language targeting on the ad group, not the campaign.
    on_ad_group = channel == "DEMAND_GEN"
    ops, campaign = _campaign_shell(tmp, name, channel, daily_budget_micros, bidding,
                                    "" if on_ad_group else geo_target_ids, "" if on_ad_group else language_ids,
                                    shared_budget=shared_budget)
    ad_group = tmp.new("adGroups")
    ops.append({"adGroupOperation": {"create": {
        "resourceName": ad_group, "name": ad_group_name, "campaign": campaign,
        "status": "ENABLED", **ad_group_extra}}})
    if on_ad_group:
        ops += _targeting_ops("adGroupCriterionOperation", "adGroup", ad_group, geo_target_ids, language_ids)
    data = _mutate(tmp.cid, "googleAds", ops, validate_only)
    return _created_summary(data, title)


@ads_tool
async def create_display_campaign(
    customer_id: CustomerId,
    name: Annotated[str, Field(description="Campaign name")],
    daily_budget_micros: Annotated[int, Field(description="Daily budget in micros")],
    bidding_strategy: Annotated[str, Field(description="MAXIMIZE_CONVERSIONS, MAXIMIZE_CLICKS, TARGET_CPA or MANUAL_CPC")] = "MAXIMIZE_CLICKS",
    target_cpa_micros: Annotated[Optional[int], Field(description="Target CPA in micros (TARGET_CPA, optional for MAXIMIZE_CONVERSIONS)")] = None,
    geo_target_ids: GeoParam = "",
    language_ids: LangParam = "",
    ad_group_name: Annotated[str, Field(description="Name of the first ad group")] = "Ad group 1",
    ad_group_cpc_bid_micros: Annotated[Optional[int], Field(description="Ad group max CPC in micros (for MANUAL_CPC)")] = None,
    validate_only: ValidateOnly = False,
) -> str:
    """
    Create a Display campaign (PAUSED) with its budget, targeting and a first ad group, atomically.
    Then add an ad with create_responsive_display_ad.
    """
    bidding = _bidding(bidding_strategy, target_cpa_micros, None,
                       {"MAXIMIZE_CONVERSIONS", "MAXIMIZE_CLICKS", "TARGET_CPA", "MANUAL_CPC"})
    extra: Dict[str, Any] = {"type": "DISPLAY_STANDARD"}
    if ad_group_cpc_bid_micros:
        extra["cpcBidMicros"] = str(int(ad_group_cpc_bid_micros))
    return _campaign_with_ad_group(customer_id, name, "DISPLAY", daily_budget_micros, bidding, geo_target_ids, language_ids,
                                   ad_group_name, extra, False, validate_only, f"Display campaign '{name}' created")


@ads_tool
async def create_demand_gen_campaign(
    customer_id: CustomerId,
    name: Annotated[str, Field(description="Campaign name")],
    daily_budget_micros: Annotated[int, Field(description="Daily budget in micros")],
    bidding_strategy: Annotated[str, Field(description="MAXIMIZE_CONVERSIONS, MAXIMIZE_CLICKS, TARGET_CPA or MAXIMIZE_CONVERSION_VALUE")] = "MAXIMIZE_CLICKS",
    target_cpa_micros: Annotated[Optional[int], Field(description="Target CPA in micros (TARGET_CPA, optional for MAXIMIZE_CONVERSIONS)")] = None,
    target_roas: Annotated[Optional[float], Field(description="Optional target ROAS (with MAXIMIZE_CONVERSION_VALUE)")] = None,
    geo_target_ids: GeoParam = "",
    language_ids: LangParam = "",
    ad_group_name: Annotated[str, Field(description="Name of the first ad group")] = "Ad group 1",
    validate_only: ValidateOnly = False,
) -> str:
    """
    Create a Demand Gen campaign (PAUSED) with its budget and a first ad group, atomically.
    Demand Gen targets locations and languages per ad group, so geo_target_ids and language_ids
    are applied to the first ad group. Then add an ad with create_demand_gen_ad.
    """
    bidding = _bidding(bidding_strategy, target_cpa_micros, target_roas,
                       {"MAXIMIZE_CONVERSIONS", "MAXIMIZE_CLICKS", "TARGET_CPA", "MAXIMIZE_CONVERSION_VALUE"})
    return _campaign_with_ad_group(customer_id, name, "DEMAND_GEN", daily_budget_micros, bidding, geo_target_ids, language_ids,
                                   ad_group_name, {}, False, validate_only, f"Demand Gen campaign '{name}' created")


def _image_ad(customer_id: str, ad_group_id: str, final_url: str, ad_key: str, ad_body: dict,
              images: List[tuple], validate_only: bool, what: str) -> str:
    """Create an image-based ad; `images` is [(sources, json_key, label, required)]."""
    tmp = _TempIds(customer_id)
    ops: List[dict] = []
    for sources, key, label, required in images:
        i_ops, i_names = _image_refs(tmp, sources, label)
        if required and not i_names:
            raise AdsApiError(f"At least one image is required for {key}.")
        ops += i_ops
        if i_names:
            ad_body[key] = [{"asset": n} for n in i_names]
    ops.append({"adGroupAdOperation": {"create": {
        "adGroup": _rn(tmp.cid, "adGroups", ad_group_id), "status": "PAUSED",
        "ad": {"finalUrls": [final_url], ad_key: ad_body}}}})
    data = _mutate(tmp.cid, "googleAds", ops, validate_only)
    return f"{what} created (status: PAUSED).\n{_result_names(data)[-1]}"


@ads_tool
async def create_responsive_display_ad(
    customer_id: CustomerId,
    ad_group_id: Annotated[str, Field(description="Ad group ID in a Display campaign")],
    final_url: Annotated[str, Field(description="Landing page URL")],
    business_name: Annotated[str, Field(description="Business name, max 25 chars")],
    headlines: Annotated[str, Field(description="1-5 short headlines separated by '|', max 30 chars each")],
    long_headline: Annotated[str, Field(description="Long headline, max 90 chars")],
    descriptions: Annotated[str, Field(description="1-5 descriptions separated by '|', max 90 chars each")],
    marketing_images: Annotated[str, Field(description="Landscape 1.91:1 images, 1-15. " + ImagesHelp)],
    square_marketing_images: Annotated[str, Field(description="Square 1:1 images, 1-15. " + ImagesHelp)],
    logo_images: Annotated[str, Field(description="Optional square logos, up to 5. " + ImagesHelp)] = "",
    validate_only: ValidateOnly = False,
) -> str:
    """Create a responsive display ad (PAUSED) in a Display ad group; new images are uploaded in the same atomic request."""
    body = {"businessName": business_name, "longHeadline": {"text": long_headline},
            "headlines": [{"text": t} for t in _split(headlines, "|")],
            "descriptions": [{"text": t} for t in _split(descriptions, "|")]}
    return _image_ad(customer_id, ad_group_id, final_url, "responsiveDisplayAd", body, [
        (marketing_images, "marketingImages", "Display landscape", True),
        (square_marketing_images, "squareMarketingImages", "Display square", True),
        (logo_images, "squareLogoImages", "Display logo", False)], validate_only, "Responsive display ad")


@ads_tool
async def create_demand_gen_ad(
    customer_id: CustomerId,
    ad_group_id: Annotated[str, Field(description="Ad group ID in a Demand Gen campaign")],
    final_url: Annotated[str, Field(description="Landing page URL")],
    business_name: Annotated[str, Field(description="Business name, max 25 chars")],
    headlines: Annotated[str, Field(description="1-5 headlines separated by '|', max 40 chars each")],
    descriptions: Annotated[str, Field(description="1-5 descriptions separated by '|', max 90 chars each")],
    logo_images: Annotated[str, Field(description="Square 1:1 logos, 1-5. " + ImagesHelp)],
    marketing_images: Annotated[str, Field(description="Landscape 1.91:1 images. " + ImagesHelp)] = "",
    square_marketing_images: Annotated[str, Field(description="Square 1:1 images. " + ImagesHelp)] = "",
    portrait_marketing_images: Annotated[str, Field(description="Portrait 4:5 images. " + ImagesHelp)] = "",
    call_to_action: Annotated[str, Field(description="Optional call to action text, e.g. 'Learn more', 'Sign up', 'Shop now'")] = "",
    validate_only: ValidateOnly = False,
) -> str:
    """
    Create a Demand Gen image ad (PAUSED). At least one landscape, square or portrait image is required;
    new images are uploaded in the same atomic request.
    """
    if not (marketing_images or square_marketing_images or portrait_marketing_images):
        raise AdsApiError("Provide at least one marketing, square or portrait image.")
    body: Dict[str, Any] = {"businessName": business_name,
                            "headlines": [{"text": t} for t in _split(headlines, "|")],
                            "descriptions": [{"text": t} for t in _split(descriptions, "|")]}
    if call_to_action:
        body["callToActionText"] = call_to_action
    return _image_ad(customer_id, ad_group_id, final_url, "demandGenMultiAssetAd", body, [
        (marketing_images, "marketingImages", "Demand Gen landscape", False),
        (square_marketing_images, "squareMarketingImages", "Demand Gen square", False),
        (portrait_marketing_images, "portraitMarketingImages", "Demand Gen portrait", False),
        (logo_images, "logoImages", "Demand Gen logo", True)], validate_only, "Demand Gen ad")


# ---------------------------------------------------------------------------
# Audiences
# ---------------------------------------------------------------------------

@ads_tool
async def list_user_lists(
    customer_id: CustomerId,
    include_closed: Annotated[bool, Field(description="Also list closed lists")] = False,
) -> str:
    """List audience (remarketing / customer match) lists with IDs, type and sizes."""
    where = "" if include_closed else " WHERE user_list.membership_status = 'OPEN'"
    rows = _gaql(customer_id,
                 "SELECT user_list.id, user_list.name, user_list.type, user_list.membership_status, "
                 "user_list.membership_life_span, user_list.size_for_search, user_list.size_for_display, "
                 f"user_list.eligible_for_search FROM user_list{where} ORDER BY user_list.name")
    if not rows:
        return "No user lists found."
    return _table(
        ["ID", "Name", "Type", "Status", "Life span days", "Size search", "Size display", "Eligible for search"],
        [[_field(r, "user_list.id"), _field(r, "user_list.name"), _field(r, "user_list.type"),
          _field(r, "user_list.membership_status"), _field(r, "user_list.membership_life_span"),
          _field(r, "user_list.size_for_search", 0), _field(r, "user_list.size_for_display", 0),
          _field(r, "user_list.eligible_for_search", False)] for r in rows])


@ads_tool
async def create_website_visitors_list(
    customer_id: CustomerId,
    name: Annotated[str, Field(description="Audience list name (must be unique)")],
    url_contains: Annotated[str, Field(description="Visitors of pages whose URL contains this text, e.g. '/pricing' or 'example.com'")],
    membership_life_span_days: Annotated[int, Field(description="How long a visitor stays in the list, 1-540 days")] = 30,
    description: Annotated[str, Field(description="Optional description")] = "",
    validate_only: ValidateOnly = False,
) -> str:
    """Create a remarketing list of website visitors based on a URL rule (requires the Google tag on the site)."""
    body: Dict[str, Any] = {
        "name": name, "membershipStatus": "OPEN", "membershipLifeSpan": str(int(membership_life_span_days)),
        "ruleBasedUserList": {
            "prepopulationStatus": "REQUESTED",
            "flexibleRuleUserList": {
                "inclusiveRuleOperator": "AND",
                "inclusiveOperands": [{"rule": {"ruleItemGroups": [{"ruleItems": [{
                    "name": "url__", "stringRuleItem": {"operator": "CONTAINS", "value": url_contains}}]}]}}],
            },
        },
    }
    if description:
        body["description"] = description
    data = _mutate(customer_id, "userLists", [{"create": body}], validate_only)
    rn = _result_names(data)[0]
    return f"Website visitors list '{name}' created.\nResource name: {rn}\nID: {_id(rn)}"


@ads_tool
async def create_customer_match_list(
    customer_id: CustomerId,
    name: Annotated[str, Field(description="Audience list name (must be unique)")],
    membership_life_span_days: Annotated[int, Field(description="How long a member stays in the list, 1-540 days")] = 540,
    description: Annotated[str, Field(description="Optional description")] = "",
    validate_only: ValidateOnly = False,
) -> str:
    """
    Create an empty Customer Match list (contact-info based). Members are uploaded
    separately in the Google Ads UI or through an offline user data job.
    """
    body: Dict[str, Any] = {"name": name, "membershipStatus": "OPEN",
                            "membershipLifeSpan": str(int(membership_life_span_days)),
                            "crmBasedUserList": {"uploadKeyType": "CONTACT_INFO"}}
    if description:
        body["description"] = description
    data = _mutate(customer_id, "userLists", [{"create": body}], validate_only)
    rn = _result_names(data)[0]
    return f"Customer Match list '{name}' created (empty).\nResource name: {rn}\nID: {_id(rn)}"


def _bid_modifier(percent: Optional[float]) -> Optional[float]:
    """Convert a percent adjustment (+20, -30, -100) to a bid modifier (1.2, 0.7, 0.0)."""
    if percent is None:
        return None
    p = float(percent)
    if p < -100 or p > 900:
        raise AdsApiError("Bid adjustment must be between -100 and +900 percent.")
    return round(1 + p / 100, 4)


@ads_tool
async def add_audience(
    customer_id: CustomerId,
    user_list_id: Annotated[str, Field(description="User list ID (from list_user_lists)")],
    level: Annotated[str, Field(description="campaign or ad_group")] = "campaign",
    target_id: Annotated[str, Field(description="Campaign ID or ad group ID")] = "",
    bid_adjustment_percent: Annotated[Optional[float], Field(description="Optional bid adjustment, e.g. 20 for +20%, -30 for -30%")] = None,
    validate_only: ValidateOnly = False,
) -> str:
    """
    Attach an audience list to a campaign or ad group. By default the audience is in
    observation mode; use set_audience_targeting_mode to restrict delivery to it.
    """
    lvl = _enum(level, {"CAMPAIGN", "AD_GROUP"}, "level")
    if not target_id:
        raise AdsApiError("target_id is required.")
    body: Dict[str, Any] = {"userList": {"userList": _rn(customer_id, "userLists", user_list_id)}}
    modifier = _bid_modifier(bid_adjustment_percent)
    if modifier is not None:
        body["bidModifier"] = modifier
    if lvl == "CAMPAIGN":
        body["campaign"] = _rn(customer_id, "campaigns", target_id)
        data = _mutate(customer_id, "campaignCriteria", [{"create": body}], validate_only)
    else:
        body["adGroup"] = _rn(customer_id, "adGroups", target_id)
        body["status"] = "ENABLED"
        data = _mutate(customer_id, "adGroupCriteria", [{"create": body}], validate_only)
    return f"Audience {_id(user_list_id)} attached to {lvl.lower().replace('_', ' ')} {_id(target_id)}.\n{_result_names(data)[0]}"


@ads_tool
async def set_audience_targeting_mode(
    customer_id: CustomerId,
    mode: Annotated[str, Field(description="OBSERVATION (show to everyone, only observe/adjust bids) or TARGETING (show only to the attached audiences)")],
    level: Annotated[str, Field(description="campaign or ad_group")] = "campaign",
    target_id: Annotated[str, Field(description="Campaign ID or ad group ID")] = "",
    validate_only: ValidateOnly = False,
) -> str:
    """Switch audiences of a campaign or ad group between observation and targeting mode."""
    lvl = _enum(level, {"CAMPAIGN", "AD_GROUP"}, "level")
    m = _enum(mode, {"OBSERVATION", "TARGETING"}, "mode")
    if not target_id:
        raise AdsApiError("target_id is required.")
    collection = "campaigns" if lvl == "CAMPAIGN" else "adGroups"
    res = "campaign" if lvl == "CAMPAIGN" else "ad_group"
    rows = _gaql(customer_id, f"SELECT {res}.targeting_setting.target_restrictions FROM {res} "
                              f"WHERE {res}.id = {_id(target_id)}")
    if not rows:
        raise AdsApiError(f"{lvl.lower().replace('_', ' ')} {target_id} not found.")
    # target_restrictions is replaced as a whole, so carry the other dimensions over unchanged.
    current = _field(rows[0], f"{res}.targeting_setting.target_restrictions", []) or []
    restrictions = [r for r in current if r.get("targetingDimension") != "AUDIENCE"]
    restrictions.append({"targetingDimension": "AUDIENCE", "bidOnly": m == "OBSERVATION"})
    op = _update_op(_rn(customer_id, collection, target_id), {"targeting_setting.target_restrictions": restrictions})
    _mutate(customer_id, collection, [op], validate_only)
    return f"Audience mode of {lvl.lower().replace('_', ' ')} {_id(target_id)} set to {m}."


# ---------------------------------------------------------------------------
# Ad schedule and bid adjustments
# ---------------------------------------------------------------------------

DAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
MINUTES = {0: "ZERO", 15: "FIFTEEN", 30: "THIRTY", 45: "FORTY_FIVE"}


def _parse_days(token: str) -> List[str]:
    token = token.upper()
    if token in ("ALL", "DAILY", "EVERYDAY"):
        return list(DAYS)
    if token == "WEEKDAYS":
        return DAYS[:5]
    if token == "WEEKEND":
        return DAYS[5:]

    def one(t):
        hits = [d for d in DAYS if d.startswith(t)] if len(t) >= 2 else []
        if len(hits) != 1:
            raise AdsApiError(f"Unknown day: {t!r}")
        return DAYS.index(hits[0])

    if "-" in token:
        a, b = (one(t) for t in token.split("-", 1))
        return DAYS[a:b + 1] if a <= b else DAYS[a:] + DAYS[:b + 1]
    return [DAYS[one(token)]]


def _parse_time(token: str) -> tuple:
    h, _, m = token.partition(":")
    hour, minute = int(h), int(m or 0)
    if not (0 <= hour <= 24) or minute not in MINUTES or (hour == 24 and minute):
        raise AdsApiError(f"Invalid time {token!r}: hours 0-24, minutes only 00, 15, 30 or 45.")
    return hour, MINUTES[minute]


def _parse_schedule(schedule: str) -> List[dict]:
    entries = []
    for part in _split(schedule, ";"):
        m = re.fullmatch(r"([A-Za-z\-]+)\s+(\d{1,2}(?::\d{2})?)\s*-\s*(\d{1,2}(?::\d{2})?)(?:\s+([+-]?\d+(?:\.\d+)?)\s*%)?", part)
        if not m:
            raise AdsApiError(f"Cannot parse schedule entry {part!r}. Expected e.g. 'MON-FRI 9-18' or 'SAT 10:00-14:30 -20%'.")
        (sh, sm), (eh, em) = _parse_time(m.group(2)), _parse_time(m.group(3))
        for day in _parse_days(m.group(1)):
            e: Dict[str, Any] = {"adSchedule": {"dayOfWeek": day, "startHour": sh, "startMinute": sm,
                                                "endHour": eh, "endMinute": em}}
            if m.group(4) is not None:
                e["bidModifier"] = _bid_modifier(float(m.group(4)))
            entries.append(e)
    if not entries:
        raise AdsApiError("Schedule is empty.")
    return entries


@ads_tool
async def set_ad_schedule(
    customer_id: CustomerId,
    campaign_id: Annotated[str, Field(description="Campaign ID")],
    schedule: Annotated[str, Field(description=(
        "Entries separated by ';'. Each: DAYS START-END [ADJUSTMENT%]. Examples: 'MON-FRI 9-18', "
        "'SAT 10:00-14:30 -20%', 'ALL 0-24'. Days: MON..SUN, ranges, WEEKDAYS, WEEKEND, ALL. "
        "Minutes only 00/15/30/45. Times are in the account time zone."))],
    replace_existing: Annotated[bool, Field(description="Remove the campaign's current schedule first (recommended)")] = True,
    validate_only: ValidateOnly = False,
) -> str:
    """Set when a campaign's ads run, optionally with bid adjustments per time slot. Ads do not run outside the listed slots."""
    cid = format_customer_id(customer_id)
    campaign = _rn(cid, "campaigns", campaign_id)
    ops: List[dict] = []
    removed = 0
    if replace_existing:
        rows = _gaql(cid, "SELECT campaign_criterion.resource_name FROM campaign_criterion "
                          f"WHERE campaign.id = {_id(campaign_id)} AND campaign_criterion.type = 'AD_SCHEDULE'")
        ops += [{"remove": _field(r, "campaign_criterion.resource_name")} for r in rows]
        removed = len(rows)
    entries = _parse_schedule(schedule)
    ops += [{"create": {"campaign": campaign, **e}} for e in entries]
    _mutate(cid, "campaignCriteria", ops, validate_only)
    return f"Ad schedule set for campaign {_id(campaign_id)}: {len(entries)} slot(s) added, {removed} old slot(s) removed."


@ads_tool
async def clear_ad_schedule(
    customer_id: CustomerId,
    campaign_id: Annotated[str, Field(description="Campaign ID")],
    validate_only: ValidateOnly = False,
) -> str:
    """Remove the ad schedule of a campaign so its ads run all day, every day."""
    cid = format_customer_id(customer_id)
    rows = _gaql(cid, "SELECT campaign_criterion.resource_name FROM campaign_criterion "
                      f"WHERE campaign.id = {_id(campaign_id)} AND campaign_criterion.type = 'AD_SCHEDULE'")
    if not rows:
        return "The campaign has no ad schedule; it already runs all the time."
    _mutate(cid, "campaignCriteria", [{"remove": _field(r, "campaign_criterion.resource_name")} for r in rows], validate_only)
    return f"Removed {len(rows)} schedule slot(s) from campaign {_id(campaign_id)}."


DEVICE_CRITERION_IDS = {"DESKTOP": 30000, "MOBILE": 30001, "TABLET": 30002, "CONNECTED_TV": 30004}


@ads_tool
async def set_device_bid_adjustment(
    customer_id: CustomerId,
    campaign_id: Annotated[str, Field(description="Campaign ID")],
    device: Annotated[str, Field(description="MOBILE, DESKTOP, TABLET or CONNECTED_TV")],
    percent: Annotated[float, Field(description="Adjustment in percent: 20 = +20%, -30 = -30%, -100 = do not show on this device, 0 = no adjustment")],
    validate_only: ValidateOnly = False,
) -> str:
    """Set a campaign-level bid adjustment for a device type."""
    cid = format_customer_id(customer_id)
    dev = _enum(device, set(DEVICE_CRITERION_IDS), "device")
    rn = f"customers/{cid}/campaignCriteria/{_id(campaign_id)}~{DEVICE_CRITERION_IDS[dev]}"
    _mutate(cid, "campaignCriteria", [_update_op(rn, {"bid_modifier": _bid_modifier(percent)})], validate_only)
    return f"{dev} bid adjustment of campaign {_id(campaign_id)} set to {float(percent):+g}%."


@ads_tool
async def set_location_bid_adjustment(
    customer_id: CustomerId,
    campaign_id: Annotated[str, Field(description="Campaign ID")],
    geo_target_id: Annotated[str, Field(description="Geo target ID of a location already targeted by the campaign")],
    percent: Annotated[float, Field(description="Adjustment in percent: 20 = +20%, -30 = -30%, 0 = no adjustment")],
    validate_only: ValidateOnly = False,
) -> str:
    """Set a bid adjustment for a location the campaign already targets."""
    cid = format_customer_id(customer_id)
    rn = f"customers/{cid}/campaignCriteria/{_id(campaign_id)}~{_id(geo_target_id, 'geo target ID')}"
    _mutate(cid, "campaignCriteria", [_update_op(rn, {"bid_modifier": _bid_modifier(percent)})], validate_only)
    return f"Location {_id(geo_target_id)} bid adjustment of campaign {_id(campaign_id)} set to {float(percent):+g}%."


# ---------------------------------------------------------------------------
# Recommendations
# ---------------------------------------------------------------------------

@ads_tool
async def list_recommendations(
    customer_id: CustomerId,
    types: Annotated[str, Field(description="Optional comma-separated recommendation types, e.g. KEYWORD, CAMPAIGN_BUDGET, RESPONSIVE_SEARCH_AD_ASSET")] = "",
    campaign_id: Annotated[Optional[str], Field(description="Only recommendations for this campaign")] = None,
    limit: Annotated[int, Field(description="Maximum rows")] = 50,
) -> str:
    """List Google's optimization recommendations with their estimated impact and the resource names needed to apply or dismiss them."""
    cid = format_customer_id(customer_id)
    where = []
    wanted = [re.sub(r"[^A-Z0-9_]", "", t.upper()) for t in _split(types)]
    if wanted:
        where.append("recommendation.type IN (" + ", ".join(f"'{t}'" for t in wanted) + ")")
    if campaign_id:
        where.append(f"recommendation.campaign = 'customers/{cid}/campaigns/{_id(campaign_id)}'")
    rows = _gaql(cid, "SELECT recommendation.resource_name, recommendation.type, recommendation.campaign, "
                      "recommendation.impact, recommendation.dismissed FROM recommendation"
                      + (f" WHERE {' AND '.join(where)}" if where else "") + f" LIMIT {int(limit)}")
    if not rows:
        return "No recommendations found."

    def delta(r, key, money=False):
        base = _field(r, "recommendation.impact", {}).get("baseMetrics", {}).get(key)
        pot = _field(r, "recommendation.impact", {}).get("potentialMetrics", {}).get(key)
        if base is None and pot is None:
            return "-"
        fmt = _money if money else (lambda v: f"{float(v or 0):g}")
        return f"{fmt(base or 0)} -> {fmt(pot or 0)}"

    return _table(
        ["Type", "Campaign", "Impressions", "Clicks", _cur("Cost", cid), "Conversions", "Resource name"],
        [[_field(r, "recommendation.type"), _field(r, "recommendation.campaign").rsplit("/", 1)[-1],
          delta(r, "impressions"), delta(r, "clicks"), delta(r, "costMicros", True), delta(r, "conversions"),
          _field(r, "recommendation.resource_name")] for r in rows])


def _recommendation_ops(customer_id: str, resource_names: str) -> List[dict]:
    ops = []
    for name in _split(resource_names):
        if not re.fullmatch(r"customers/\d+/recommendations/[^/\s]+", name):
            raise AdsApiError(f"Not a recommendation resource name: {name}")
        ops.append({"resourceName": name})
    if not ops:
        raise AdsApiError("No recommendation resource names provided.")
    return ops


@ads_tool
async def apply_recommendations(
    customer_id: CustomerId,
    resource_names: Annotated[str, Field(description="Comma-separated recommendation resource names from list_recommendations")],
) -> str:
    """
    Apply recommendations with Google's suggested default parameters. This changes the account
    immediately (budgets, keywords, bids, ads, depending on the type) and has no dry-run mode.
    """
    cid = format_customer_id(customer_id)
    if FORCE_VALIDATE_ONLY:
        raise AdsApiError("GOOGLE_ADS_VALIDATE_ONLY is set, and applying recommendations has no dry-run mode. Nothing was applied.")
    ops = _recommendation_ops(cid, resource_names)
    data = _api_post(f"customers/{cid}/recommendations:apply", {"operations": ops, "partialFailure": True})
    ok = sum(1 for r in data.get("results", []) if r.get("resourceName"))
    return f"Applied {ok} of {len(ops)} recommendation(s)." + _partial_failure_note(data)


@ads_tool
async def dismiss_recommendations(
    customer_id: CustomerId,
    resource_names: Annotated[str, Field(description="Comma-separated recommendation resource names from list_recommendations")],
) -> str:
    """Dismiss recommendations so they no longer appear. Does not change campaigns."""
    cid = format_customer_id(customer_id)
    if FORCE_VALIDATE_ONLY:
        raise AdsApiError("GOOGLE_ADS_VALIDATE_ONLY is set, and dismissing recommendations has no dry-run mode. Nothing was dismissed.")
    ops = _recommendation_ops(cid, resource_names)
    data = _api_post(f"customers/{cid}/recommendations:dismiss", {"operations": ops, "partialFailure": True})
    ok = sum(1 for r in data.get("results", []) if r.get("resourceName"))
    return f"Dismissed {ok} of {len(ops)} recommendation(s)." + _partial_failure_note(data)


if __name__ == "__main__":
    # Start the MCP server on stdio transport
    mcp.run(transport="stdio")
