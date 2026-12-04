# Google Ads MCP

![Google Ads MCP](bg.jpeg)

> **About this fork:** This repository is a fork of [cohnen/mcp-google-ads](https://github.com/cohnen/mcp-google-ads) (original work by Ernesto Cohnen, MIT licensed). It is maintained for additional tooling and experiments by [x777](https://github.com/x777) (diyasrv@gmail.com). Upstream attribution is preserved throughout — see `LICENSE` for the original copyright.

A tool that connects [Google Ads](https://ads.google.com/) with Claude AI, allowing you to analyze your advertising data through natural language conversations. This integration gives you access to campaign information, performance metrics, keyword analytics, and ad management—all through simple chat with Claude.

---

## What Can This Tool Do For Advertising Professionals?

1. **Account Management**  
   - See all your Google Ads accounts in one place
   - Get account details and basic campaign information

2. **Campaign Analytics & Reporting**  
   - Discover which campaigns are performing best
   - Track impressions, clicks, conversions, and cost metrics
   - Analyze performance trends over time
   - Compare different time periods to spot changes
   - **Visualize your data** with charts and graphs created by Claude

3. **Keyword & Ad Performance**  
   - Identify top and underperforming keywords
   - Analyze ad copy effectiveness 
   - Check quality scores and competitive metrics
   - Get actionable insights on how to improve your campaigns

4. **Budget & Bid Management**  
   - Monitor campaign budgets and spending
   - Analyze bid strategies and performance
   - Identify opportunities for optimization
   - Get recommendations for budget allocation

5. **Campaign Creation & Management** *(fork additions)*
   - Create budgets, Search campaigns, ad groups, keywords, and Responsive Search Ads end-to-end
   - Pause, enable, or remove campaigns and ad groups
   - Manage geo and language targeting
   - Add or remove campaign-level negative keywords
   - Change bidding strategy on the fly
   - Attach callout and sitelink extensions to campaigns
   - Edit existing campaigns, budgets, ad groups, keywords and ads in place
   - Create Performance Max, Display and Demand Gen campaigns
   - Attach structured snippet, call, price, promotion and image extensions

6. **Research & Planning** *(fork additions)*
   - Search terms report: see what people actually typed and find negative keyword candidates
   - Keyword Planner: new keyword ideas, search volume, bid ranges and click/cost forecasts
   - Review Google's recommendations and apply or dismiss them

7. **Conversions & Audiences** *(fork additions)*
   - Create and edit conversion actions and get their tag snippets
   - Create remarketing lists, attach audiences, set ad schedules and device/location bid adjustments

8. **Safe Changes** *(fork additions)*
   - Dry-run any change with `validate_only` before it touches the account
   - New campaigns are always created paused

---

## Google Ads MCP Architecture Flow

```mermaid
flowchart TB
    User(User) -->|Interacts with| Claude
    Claude(Claude AI Assistant) -->|Makes requests to| MCP[Google Ads MCP Server]
    User -->|Can also use| Cursor[Cursor AI Code Editor]
    Cursor -->|Makes requests to| MCP
    
    subgraph "MCP Server"
        FastMCP[FastMCP Server] 
        Tools[Available Tools]
        Auth[Authentication]
        
        FastMCP -->|Exposes| Tools
        FastMCP -->|Uses| Auth
    end
    
    subgraph "Google Ads Tools"
        ListAccounts[list_accounts]
        ExecuteGAQL[execute_gaql_query]
        CampaignPerf[get_campaign_performance]
        AdPerf[get_ad_performance]
        RunGAQL[run_gaql]
    end
    
    Tools -->|Includes| ListAccounts
    Tools -->|Includes| ExecuteGAQL
    Tools -->|Includes| CampaignPerf
    Tools -->|Includes| AdPerf
    Tools -->|Includes| RunGAQL
    
    subgraph "Authentication"
        OAuth[OAuth 2.0 Client ID]
        ServiceAccount[Service Account]
        Credentials[Google Ads API Credentials]
        
        OAuth -->|Provides| Credentials
        ServiceAccount -->|Provides| Credentials
    end
    
    MCP -->|Communicates with| GoogleAdsAPI[Google Ads API]
    GoogleAdsAPI -->|Returns| AdData[Advertising Data]
    AdData -->|Analyzed by| Claude
    AdData -->|Visualized by| Claude
    AdData -->|Can be used by| Cursor
    
    Credentials -->|Authorizes| GoogleAdsAPI
    
    subgraph "Configuration"
        EnvVars[Environment Variables]
        ConfigFiles[Configuration Files]
        
        EnvVars -->|Configures| MCP
        ConfigFiles -->|Configures| Claude
        ConfigFiles -->|Configures| Cursor
    end
```

## Available Tools

Here's what you can ask Claude to do once you've set up this integration:

| **What You Can Ask For**        | **What It Does**                                            | **What You'll Need to Provide**                                 |
|---------------------------------|-------------------------------------------------------------|----------------------------------------------------------------|
| `list_accounts`                 | Shows all your Google Ads accounts                          | Nothing - just ask!                                             |
| `execute_gaql_query`            | Runs a Google Ads Query Language query                      | Your account ID and a GAQL query                               |
| `get_campaign_performance`      | Shows campaign metrics with performance data                | Your account ID and time period                                 |
| `get_ad_performance`            | Detailed analysis of your ad creative performance           | Your account ID and time period                                 |
| `run_gaql`                      | Runs any arbitrary GAQL query with formatting options       | Your account ID, query, and format (table, JSON, or CSV)        |
| `get_account_currency`          | Shows the currency the account is billed in                 | Your account ID                                                 |
| `get_ad_creatives`              | Lists ad headlines, descriptions and final URLs             | Your account ID                                                 |
| `get_image_assets`              | Lists image assets with their URLs and sizes                | Your account ID                                                 |
| `download_image_asset`          | Saves one image asset to a local folder                     | Your account ID, asset ID and output folder                     |
| `get_asset_usage`               | Shows which campaigns and ad groups use an asset            | Your account ID, optionally an asset ID                         |
| `analyze_image_assets`          | Performance metrics for image assets                        | Your account ID and time period                                 |

The server exposes 74 tools in total; the rest are listed in the sections below.

Money amounts are in the account's currency. The tools added in the sections below label them with the currency code, for example `Cost (UAH)`; amounts you pass in are in micros of that same currency (1,000,000 micros = 1 unit).

### Campaign Management Tools (Fork Additions)

These tools are added by this fork on top of upstream `cohnen/mcp-google-ads`. They let Claude create and manage Search campaigns end-to-end, not just read data.

| **Tool**                              | **What It Does**                                                                                              |
|---------------------------------------|---------------------------------------------------------------------------------------------------------------|
| `create_campaign_budget`              | Create a campaign budget. Returns the budget resource name for use in `create_search_campaign`.               |
| `create_search_campaign`              | Create a Search campaign (PAUSED by default for safety review before activation).                             |
| `create_ad_group`                     | Create an ad group (Search by default; Display or Demand Gen via `ad_group_type`).                            |
| `create_keywords`                     | Add keywords to an ad group.                                                                                  |
| `create_responsive_search_ad`         | Create a Responsive Search Ad (RSA) — the standard Google Search ad format.                                   |
| `update_campaign_status`              | Pause, enable, or remove a campaign.                                                                          |
| `update_ad_group_status`              | Pause, enable, or remove a single ad group.                                                                   |
| `add_campaign_geo_targets`            | Add geographic location targets to a campaign.                                                                |
| `remove_campaign_geo_targets`         | Remove geographic location targets from a campaign.                                                           |
| `add_campaign_language_targets`       | Add language targets to a campaign.                                                                           |
| `add_negative_keywords`               | Add campaign-level negative keywords to block ads from showing on specific searches.                          |
| `remove_campaign_negative_keywords`   | Detach campaign-level negative keywords by their exact text.                                                  |
| `set_bidding_strategy`                | Change a campaign's bidding strategy.                                                                         |
| `add_campaign_callout_assets`         | Create callout assets and attach them to a campaign.                                                          |
| `remove_campaign_callout_assets`      | Detach callout assets from a campaign by their exact text.                                                    |
| `add_campaign_sitelink_assets`        | Create sitelink assets and attach them to a campaign.                                                         |

> **Safety note:** every tool that creates a campaign (`create_search_campaign`, `create_performance_max_campaign`, `create_display_campaign`, `create_demand_gen_campaign`) creates it PAUSED so you can review it before activation. Use `update_campaign_status` to enable it.

### Dry run (`validate_only`)

Every write tool accepts `validate_only: true`. Google Ads then validates the request and reports any errors, but nothing is created or changed. Tools that do several writes in one atomic request (Performance Max, Display, Demand Gen, the asset tools below) are validated as a whole; the older multi-step tools (`add_campaign_callout_assets`, `add_campaign_sitelink_assets`) validate only their first write.

Set `GOOGLE_ADS_VALIDATE_ONLY=true` in the environment to force dry-run mode for all write tools. `apply_recommendations` and `dismiss_recommendations` have no dry-run mode in the API; with the variable set they refuse to run.

### Editing existing campaigns

| **Tool**                          | **What It Does**                                                                                   |
|-----------------------------------|----------------------------------------------------------------------------------------------------|
| `update_campaign`                 | Change name, status, start/end dates and networks of a campaign.                                    |
| `update_campaign_budget`          | Change a budget by campaign ID or budget ID (daily amount, or the total for a campaign total budget). |
| `update_ad_group`                 | Change name, status or default CPC bid of an ad group.                                               |
| `list_ad_groups`                  | List ad groups with IDs, status, type and bid.                                                      |
| `list_keywords`                   | List keywords with criterion IDs, bids, quality score and metrics.                                  |
| `update_keywords`                 | Pause/enable keywords, change their bid or final URL.                                               |
| `remove_keywords`                 | Permanently remove keywords from an ad group.                                                       |
| `add_ad_group_negative_keywords`  | Add negative keywords at ad group level.                                                            |
| `create_negative_keyword_list`    | Create a shared negative keyword list and attach it to campaigns.                                   |
| `update_ad_status`                | Enable, pause or remove ads.                                                                        |
| `update_responsive_search_ad`     | Edit headlines, descriptions, URL and paths of an existing RSA in place.                            |

### Search terms, keyword planning and lookups

| **Tool**                          | **What It Does**                                                                                   |
|-----------------------------------|----------------------------------------------------------------------------------------------------|
| `get_search_terms`                | Search terms report with filters (not yet added, zero conversions, min clicks/cost).                |
| `generate_keyword_ideas`          | Keyword Planner ideas from seed keywords and/or a URL, with volume, competition and bid range.      |
| `get_keyword_historical_metrics`  | Volume, competition and bid range for an exact list of keywords.                                    |
| `forecast_keywords`               | Expected clicks, average CPC and cost for keywords at a given bid.                                  |
| `search_geo_targets`              | Find geo target IDs by location name.                                                               |
| `search_languages`                | Find language IDs.                                                                                  |
| `list_resources`                  | List resources usable in GAQL `FROM` clauses.                                                       |

### Conversions

| **Tool**                          | **What It Does**                                                                                   |
|-----------------------------------|----------------------------------------------------------------------------------------------------|
| `list_conversion_actions`         | List conversion actions with type, category, status, counting and value settings.                   |
| `create_conversion_action`        | Create a conversion action (website tag, offline import, calls).                                    |
| `update_conversion_action`        | Change name, status, category, value, counting, lookback window, primary/secondary.                 |
| `get_conversion_tag`              | Get the global site tag and event snippet for a conversion action.                                  |

Uploading offline click conversions is not included: Google no longer lets new integrations use `UploadClickConversions` and directs them to the separate Data Manager API.

### Assets (extensions)

These attach at `account`, `campaign` or `ad_group` level (`level` + `target_id`).

| **Tool**                          | **What It Does**                                                                                   |
|-----------------------------------|----------------------------------------------------------------------------------------------------|
| `upload_image_asset`              | Upload an image (public URL, or file in `GOOGLE_ADS_IMAGE_DIR`) to the asset library.               |
| `add_image_extension`             | Attach an image extension to a campaign or ad group.                                                |
| `add_structured_snippet_asset`    | Create and attach a structured snippet.                                                             |
| `add_call_asset`                  | Create and attach a call (phone number) extension.                                                  |
| `add_price_asset`                 | Create and attach a price extension.                                                                |
| `add_promotion_asset`             | Create and attach a promotion extension (percent or money off).                                     |
| `list_linked_assets`              | List attached assets with the link resource names.                                                  |
| `remove_asset_link`               | Detach assets; the assets stay in the library.                                                      |

### Performance Max, Display and Demand Gen

Each tool sends one atomic request: either everything is created or nothing is.

Images can be existing asset IDs, public `https://` URLs, or local files. URLs whose host resolves to a private, loopback or link-local address are refused, and redirects are re-checked. Local files are disabled by default: set `GOOGLE_ADS_IMAGE_DIR` to a folder, and only PNG/JPEG/GIF files inside it can be uploaded.

| **Tool**                          | **What It Does**                                                                                   |
|-----------------------------------|----------------------------------------------------------------------------------------------------|
| `create_performance_max_campaign` | Budget, campaign, targeting, asset group and all text/image assets.                                 |
| `create_display_campaign`         | Budget, campaign, targeting and a first ad group.                                                   |
| `create_responsive_display_ad`    | Responsive display ad in a Display ad group.                                                        |
| `create_demand_gen_campaign`      | Budget, campaign and a first ad group (targeting is applied to the ad group).                       |
| `create_demand_gen_ad`            | Demand Gen image ad.                                                                                |

### Audiences, schedule and bid adjustments

| **Tool**                          | **What It Does**                                                                                   |
|-----------------------------------|----------------------------------------------------------------------------------------------------|
| `list_user_lists`                 | List audience lists with type and sizes.                                                            |
| `create_website_visitors_list`    | Remarketing list of visitors by URL rule.                                                           |
| `create_customer_match_list`      | Empty Customer Match list.                                                                          |
| `add_audience`                    | Attach an audience to a campaign or ad group, optionally with a bid adjustment.                     |
| `set_audience_targeting_mode`     | Switch audiences between observation and targeting.                                                 |
| `set_ad_schedule`                 | Set when ads run, e.g. `MON-FRI 9-18; SAT 10:00-14:30 -20%`.                                        |
| `clear_ad_schedule`               | Remove the schedule so ads run all the time.                                                        |
| `set_device_bid_adjustment`       | Bid adjustment for mobile, desktop, tablet or connected TV.                                         |
| `set_location_bid_adjustment`     | Bid adjustment for a targeted location.                                                             |

### Recommendations

| **Tool**                          | **What It Does**                                                                                   |
|-----------------------------------|----------------------------------------------------------------------------------------------------|
| `list_recommendations`            | List Google's recommendations with estimated impact.                                                |
| `apply_recommendations`           | Apply recommendations. Changes the account immediately; no dry run.                                 |
| `dismiss_recommendations`         | Dismiss recommendations.                                                                            |

### API version

The server uses Google Ads API v26 (supported until November 2027). Set `GOOGLE_ADS_API_VERSION` to use another version without editing the code.

### Using the Advanced Query Tools

The `run_gaql` tool is especially powerful as it allows you to run any custom Google Ads Query Language (GAQL) query. Here are some example queries you can use:

### Example 1: Basic campaign metrics

```sql
SELECT 
    campaign.name, 
    metrics.clicks, 
    metrics.impressions 
FROM campaign 
WHERE segments.date DURING LAST_7DAYS
```

### Example 2: Ad group performance

```sql
SELECT 
    ad_group.name, 
    metrics.conversions, 
    metrics.cost_micros 
FROM ad_group 
WHERE metrics.clicks > 100
```

### Example 3: Keyword analysis

```sql
SELECT 
    keyword.text, 
    metrics.average_position, 
    metrics.ctr 
FROM keyword_view 
ORDER BY metrics.impressions DESC
```

*For a complete list of all available tools and their detailed descriptions, ask Claude to "list tools" after setup.*

---

## Getting Started (No Coding Experience Required!)

### 1. Set Up Google Ads API Access

Before using this tool, you'll need to create API credentials that allow Claude to access your Google Ads data. You can choose between two authentication methods:

#### Option A: OAuth 2.0 Client ID (User Authentication)

Best for individual users or desktop applications:

1. Go to the [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project or select an existing one
3. Enable the Google Ads API
4. Go to "Credentials" → "Create Credentials" → "OAuth Client ID"
5. Choose "Desktop Application" as the application type
6. Download the OAuth client configuration file (client_secret.json)
7. Create a Google Ads API Developer token (see below)

#### Option B: Service Account (Server-to-Server Authentication)

Better for automated systems or managing multiple accounts:

1. Go to the [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project or select an existing one
3. Enable the Google Ads API
4. Go to "Credentials" → "Create Credentials" → "Service Account"
5. Download the service account key file (JSON)
6. Grant the service account access to your Google Ads accounts
7. Create a Google Ads API Developer token (see below)

#### Authentication Token Refreshing

The application now includes robust token refresh handling:

- **OAuth 2.0 Tokens**: The tool will automatically refresh expired OAuth tokens when possible, or prompt for re-authentication if the refresh token is invalid.
- **Service Account Tokens**: Service account tokens are automatically generated and refreshed as needed without user intervention.

#### Authentication Method Comparison

Choose OAuth 2.0 Client ID if:

- You're building a desktop application
- Users need to explicitly grant access
- You're managing a single account or a few personal accounts
- You want users to have control over access permissions

Choose Service Account if:

- You're building an automated system
- You need server-to-server authentication
- You're managing multiple accounts programmatically
- You don't want/need user interaction for authentication
- You need automatic token refreshing without user intervention

#### Getting a Developer Token

1. Sign in to your Google Ads account at [https://ads.google.com](https://ads.google.com)
2. Click on Tools & Settings (wrench icon) in the top navigation
3. Under "Setup", click "API Center"
4. If you haven't already, accept the Terms of Service
5. Click "Apply for token" 
6. Fill out the application form with details about how you plan to use the API
7. Submit the application and wait for approval (usually 1-3 business days)

Note: Initially, you'll get a test Developer Token that has some limitations. Once you've tested your implementation, you can apply for a production token that removes these restrictions.

### Understanding the Login Customer ID

The `GOOGLE_ADS_LOGIN_CUSTOMER_ID` is optional and is primarily used when:

- You're working with a Google Ads Manager Account (MCC)
- You need to access multiple client accounts under that manager account

The Login Customer ID should be your Manager Account ID (format: XXX-XXX-XXXX) if:

- You're accessing multiple accounts under a manager account
- You want to use manager account credentials to access client accounts

You can skip this setting if:

- You're only accessing a single Google Ads account
- You're using credentials directly from the account you want to access

To find your Manager Account ID:

1. Sign in to your Google Ads Manager Account
2. Click on the settings icon (gear)
3. Your Manager Account ID will be displayed in the format XXX-XXX-XXXX
4. Download the credentials file (a JSON file)

**🎬 Watch this beginner-friendly tutorial on Youtube:**
COMING SOON

### 2. Install Required Software

You'll need to install these tools on your computer:

- [Python](https://www.python.org/downloads/) (version 3.11 or newer) - This runs the connection between Google Ads and Claude
- [Node.js](https://nodejs.org/en) - Required for running the MCP inspector and certain MCP components
- [Claude Desktop](https://claude.ai/download) - The AI assistant you'll chat with

Make sure both Python and Node.js are properly installed and available in your system path before proceeding.

### 3. Download the Google Ads MCP 

You need to download this tool to your computer. The easiest way is:

1. Click the green "Code" button at the top of this page
2. Select "Download ZIP"
3. Unzip the downloaded file to a location you can easily find (like your Documents folder)

Alternatively, if you're familiar with Git:

```bash
git clone https://github.com/x777/mcp-google-ads.git
```

### 4. Install Required Components

Open your computer's Terminal (Mac) or Command Prompt (Windows):

1. Navigate to the folder where you unzipped the files:

   ```bash
   # Example (replace with your actual path):
   cd ~/Documents/mcp-google-ads-main
   ```

2. Create a virtual environment (this keeps the project dependencies isolated):

   ```bash
   # Using uv (recommended):
   uv venv .venv
   
   # If uv is not installed, install it first:
   pip install uv
   # Then create the virtual environment:
   uv venv .venv

   # OR using standard Python:
   python -m venv .venv
   ```

   **Note:** If you get a "pip not found" error when trying to install uv, see the "If you get 'pip not found' error" section below.

3. Activate the virtual environment:

   ```bash
   # On Mac/Linux:
   source .venv/bin/activate
   
   # On Windows:
   .venv\Scripts\activate
   ```

4. Install the required dependencies:

   ```bash
   # Using uv:
   uv pip install -r requirements.txt

   # OR using standard pip:
   pip install -r requirements.txt
   
   # If you encounter any issues with the MCP package, install it separately:
   pip install mcp
   ```

   **If you get "pip not found" error:**

   ```bash
   # First ensure pip is installed and updated:
   python3 -m ensurepip --upgrade
   python3 -m pip install --upgrade pip
   
   # Then try installing the requirements again:
   python3 -m pip install -r requirements.txt
   
   # Or to install uv:
   python3 -m pip install uv
   ```

When you see `(.venv)` at the beginning of your command prompt, it means the virtual environment is active and the dependencies will be installed there without affecting your system Python installation.

### 5. Setting Up Environment Configuration

The Google Ads MCP now supports environment file configuration for easier setup.

#### Using .env File (Recommended)

1. Copy the `.env.example` file to `.env` in your project directory:

   ```bash
   cp .env.example .env
   ```

2. Edit the `.env` file with your actual configuration values:

   ```bash
   # Edit the .env file with your favorite text editor
   # For Mac:
   nano .env
   
   # For Windows:
   notepad .env
   ```

3. Set the following values in your `.env` file:

   ```
   # Authentication Type: "oauth" or "service_account"
   GOOGLE_ADS_AUTH_TYPE=oauth
   
   # Path to your credentials file (OAuth client secret or service account key)
   GOOGLE_ADS_CREDENTIALS_PATH=/path/to/your/credentials.json
   
   # Your Google Ads Developer Token
   GOOGLE_ADS_DEVELOPER_TOKEN=your_developer_token_here
   
   # Optional: Manager Account ID (if applicable)
   GOOGLE_ADS_LOGIN_CUSTOMER_ID=your_manager_account_id
   ```

4. Save the file.

The application will automatically load these values from the `.env` file when it starts.

#### Using Direct Environment Variables

You can also set environment variables directly in your system or in the configuration files for Claude or Cursor:

##### For Claude Desktop

```json
{
  "mcpServers": {
    "googleAdsServer": {
      "command": "/FULL/PATH/TO/mcp-google-ads-main/.venv/bin/python",
      "args": ["/FULL/PATH/TO/mcp-google-ads-main/google_ads_server.py"],
      "env": {
        "GOOGLE_ADS_AUTH_TYPE": "oauth",
        "GOOGLE_ADS_CREDENTIALS_PATH": "/FULL/PATH/TO/mcp-google-ads-main/credentials.json",
        "GOOGLE_ADS_DEVELOPER_TOKEN": "YOUR_DEVELOPER_TOKEN_HERE",
        "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "YOUR_MANAGER_ACCOUNT_ID_HERE"
      }
    }
  }
}
```

##### For Cursor

```json
{
  "mcpServers": {
    "googleAdsServer": {
      "command": "/FULL/PATH/TO/mcp-google-ads-main/.venv/bin/python",
      "args": ["/FULL/PATH/TO/mcp-google-ads-main/google_ads_server.py"],
      "env": {
        "GOOGLE_ADS_AUTH_TYPE": "oauth",
        "GOOGLE_ADS_CREDENTIALS_PATH": "/FULL/PATH/TO/mcp-google-ads-main/credentials.json",
        "GOOGLE_ADS_DEVELOPER_TOKEN": "YOUR_DEVELOPER_TOKEN_HERE",
        "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "YOUR_MANAGER_ACCOUNT_ID_HERE"
      }
    }
  }
}
```

### 6. Connect Claude to Google Ads

1. Download and install [Claude Desktop](https://claude.ai/download) if you haven't already
2. Make sure you have your Google service account credentials file saved somewhere on your computer
3. Open your computer's Terminal (Mac) or Command Prompt (Windows) and type:

```bash
# For Mac users:
nano ~/Library/Application\ Support/Claude/claude_desktop_config.json

# For Windows users:
notepad %APPDATA%\Claude\claude_desktop_config.json
```

Add the following text (this tells Claude how to connect to Google Ads):

```json
{
  "mcpServers": {
    "googleAdsServer": {
      "command": "/FULL/PATH/TO/mcp-google-ads-main/.venv/bin/python",
      "args": ["/FULL/PATH/TO/mcp-google-ads-main/google_ads_server.py"],
      "env": {
        "GOOGLE_ADS_CREDENTIALS_PATH": "/FULL/PATH/TO/mcp-google-ads-main/service_account_credentials.json",
        "GOOGLE_ADS_DEVELOPER_TOKEN": "YOUR_DEVELOPER_TOKEN_HERE",
        "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "YOUR_MANAGER_ACCOUNT_ID_HERE"
      }
    }
  }
}
```

**Important:** Replace all paths and values with the actual information for your account:

- The first path should point to the Python executable inside your virtual environment
- The second path should point to the `google_ads_server.py` file inside the folder you unzipped
- The third path should point to your Google service account credentials JSON file
- Add your Google Ads Developer Token 
- Add your Google Ads Manager Account ID (if applicable)

Examples:

- Mac: 
  - Python path: `/Users/YOUR-USERNAME/Documents/mcp-google-ads/.venv/bin/python`
  - Script path: `/Users/YOUR-USERNAME/Documents/mcp-google-ads/google_ads_server.py`
- Windows: 
  - Python path: `C:\\Users\\YOUR-USERNAME\\Documents\\mcp-google-ads\\.venv\\Scripts\\python.exe`
  - Script path: `C:\\Users\\YOUR-USERNAME\\Documents\\mcp-google-ads\\google_ads_server.py`

4. Save the file:

   - Mac: Press Ctrl+O, then Enter, then Ctrl+X to exit
   - Windows: Click File > Save, then close Notepad

5. Restart Claude Desktop

6. When Claude opens, you should now see Google Ads tools available in the tools section

### 5a. Connect to Cursor (AI Code Editor)

Cursor is an AI-powered code editor that can be enhanced with MCP tools. You can integrate this Google Ads MCP tool with Cursor to analyze advertising data directly within your coding environment.

#### Setting Up Cursor Integration

1. If you haven't already, download and install [Cursor](https://cursor.sh/) 
2. Create a Cursor MCP configuration file:

   **For project-specific configuration:**
   Create a `.cursor/mcp.json` file in your project directory.

   **For global configuration (available in all projects):**
   Create a `~/.cursor/mcp.json` file in your home directory.

3. Add the following configuration to your MCP config file:

   ```json
   {
     "mcpServers": {
       "googleAdsServer": {
         "command": "/FULL/PATH/TO/mcp-google-ads-main/.venv/bin/python",
         "args": ["/FULL/PATH/TO/mcp-google-ads-main/google_ads_server.py"],
         "env": {
           "GOOGLE_ADS_CREDENTIALS_PATH": "/FULL/PATH/TO/mcp-google-ads-main/service_account_credentials.json",
           "GOOGLE_ADS_DEVELOPER_TOKEN": "YOUR_DEVELOPER_TOKEN_HERE",
           "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "YOUR_MANAGER_ACCOUNT_ID_HERE"
         }
       }
     }
   }
   ```

   **Important:** Replace all paths and values with the actual information for your account, just like in the Claude Desktop configuration.

4. Restart Cursor or reload the workspace to apply the new configuration.

5. The Google Ads MCP will now appear in Cursor's "Available Tools" section and can be used by Cursor's AI agent when needed.

#### Using Google Ads MCP in Cursor

When working in Cursor, you can ask the AI agent to use the Google Ads tools directly. For example:

- "Use the Google Ads MCP to list all my accounts and show me which ones have the highest spend."
- "Can you analyze my campaign performance for the last 30 days using the Google Ads MCP?"
- "Run a GAQL query to find my top converting keywords using the Google Ads tools."

Cursor will prompt you to approve the tool usage (unless you've enabled Yolo mode) and then display the results directly in the chat interface.

#### Cursor-Specific Features

When using the Google Ads MCP with Cursor, you can:

1. **Combine Code and Ads Analysis**: Ask Cursor to analyze your marketing-related code alongside actual campaign performance data.
2. **Generate Data Visualizations**: Request charts and visualizations of your ad performance directly in your development environment.
3. **Implement Recommendations**: Let Cursor suggest code improvements based on your actual advertising data.

This integration is particularly valuable for developers working on marketing automation, analytics dashboards, or e-commerce applications where ad performance directly impacts code decisions.

### 6. Start Analyzing Your Advertising Data!

Now you can ask Claude questions about your Google Ads data! Claude can not only retrieve the data but also analyze it, explain trends, and create visualizations to help you understand your advertising performance better.

Here are some powerful prompts you can use with each tool:

| **Tool Name**                   | **Sample Prompt**                                                                                |
|---------------------------------|--------------------------------------------------------------------------------------------------|
| `list_accounts`                 | "List all my Google Ads accounts and tell me which ones have the highest spend this month."      |
| `execute_gaql_query`            | "Execute this query for account 123-456-7890: SELECT campaign.name, metrics.clicks FROM campaign WHERE metrics.impressions > 1000" |
| `get_campaign_performance`      | "Show me the top 10 campaigns for account 123-456-7890 in the last 30 days, highlight any with ROAS below 2, and suggest optimization strategies." |
| `get_ad_performance`            | "Do a comprehensive analysis of which ad copy elements are driving the best CTR in my search campaigns and give me actionable recommendations." |
| `run_gaql`                      | "Run this query and format it as a CSV: SELECT ad_group.name, metrics.clicks, metrics.conversions FROM ad_group WHERE campaign.name LIKE '%Brand%'" |

You can also ask Claude to combine multiple tools and analyze the results. For example:

- "Find my top 20 converting keywords, check their quality scores and impression share, and create a report highlighting opportunities for scaling."

- "Analyze my account's performance trend over the last 90 days, identify my fastest-growing campaigns, and check if there are any budget limitations holding them back."

- "Compare my desktop vs. mobile ad performance, visualize the differences with charts, and recommend specific campaigns that need mobile bid adjustments based on performance gaps."

- "Identify campaigns where I'm spending the most on search terms that aren't in my keyword list, then suggest which ones should be added as exact match keywords."

Claude will use the Google Ads tools to fetch the data, present it in an easy-to-understand format, create visualizations when helpful, and provide actionable insights based on the results.

---

## Data Visualization Capabilities

Claude can help you visualize your Google Ads data in various ways:

- **Trend Charts**: See how metrics change over time
- **Comparison Graphs**: Compare different campaigns or ad groups
- **Performance Distributions**: Understand how your ads perform across devices or audiences
- **Correlation Analysis**: Identify relationships between spend and conversion metrics
- **Heatmaps**: Visualize complex datasets with color-coded representations

Simply ask Claude to "visualize" or "create a chart" when analyzing your data, and it will generate appropriate visualizations to help you understand the information better.

---

## Troubleshooting

### Python Command Not Found

On macOS, the default Python command is often `python3` rather than `python`, which can cause issues with some applications including Node.js integrations.

If you encounter errors related to Python not being found, you can create an alias:

1. Create a Python alias (one-time setup):
   ```bash
   # For macOS users:
   sudo ln -s $(which python3) /usr/local/bin/python
   
   # If that doesn't work, try finding your Python installation:
   sudo ln -s /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 /usr/local/bin/python
   ```

2. Verify the alias works:

   ```bash
   python --version
   ```

This creates a symbolic link so that when applications call `python`, they'll actually use your `python3` installation.

### Claude Configuration Issues

If you're having trouble connecting:

1. Make sure all file paths in your configuration are correct and use the full path
2. Check that your service account has access to your Google Ads accounts
3. Verify that your Developer Token is valid and correctly entered
4. Restart Claude Desktop after making any changes
5. Look for error messages in Claude's response when you try to use a tool
6. Ensure your virtual environment is activated when running the server manually

### Google Ads API Limitations

If you encounter issues related to API quotas or permissions:

1. Check your Google Ads API quota limits in the Google Cloud Console
2. Ensure your Developer Token has the appropriate access level
3. Verify that you've granted the proper permissions to your service account

### Other Unexpected Issues

If you encounter any other unexpected issues during installation or usage:

1. Copy the exact error message you're receiving
2. Contact Ernesto Cohnen at ernesto@ixigo.com for support, including:
   - What you were trying to do
   - The exact error message
   - Your operating system
   - Any steps you've already tried

You can also consult AI assistants which can often help diagnose and resolve technical issues by suggesting specific solutions for your situation.

Remember that most issues have been encountered by others before, and there's usually a straightforward solution available.

### Testing Your Setup

The repository includes test files that let you verify your Google Ads API connection is working correctly before using it with Claude or Cursor.

#### Testing Basic Functionality

1. Make sure your virtual environment is activated:

   ```bash
   # On Mac/Linux:
   source .venv/bin/activate
   
   # On Windows:
   .venv\Scripts\activate
   ```

2. Configure the environment variables in the test file or set them in your environment:
   - Open `test_google_ads_mcp.py` in a text editor
   - Find the section starting with `if not os.environ.get("GOOGLE_ADS_CREDENTIALS_PATH"):`
   - Update the placeholder values with your actual credentials or comment out this section if you've set them as environment variables

3. Run the test:
   ```bash
   python test_google_ads_mcp.py
   ```

4. The test will:
   - List all your Google Ads accounts
   - Use the first account ID to test campaign performance retrieval
   - Test ad performance data
   - Retrieve ad creatives
   - Run a sample GAQL query

#### Testing the Helper Logic Offline

`test_helpers.py` checks the pure logic behind the write tools (ID and resource-name handling, update masks, ad schedule parsing, bid adjustments, image source restrictions). It needs no credentials and makes no API calls:

```bash
python test_helpers.py
```

To try a write tool against a real account without changing anything, call it with `validate_only: true`.

#### Testing Authentication and Token Refresh

To specifically test the authentication and token refresh mechanisms:

1. Make sure your virtual environment is activated and your `.env` file is configured.

2. Run the token refresh test:
   ```bash
   python test_token_refresh.py
   ```

3. This test will:
   - Verify that credentials can be loaded from your configured auth type (OAuth or service account)
   - Display information about the current token status and expiry
   - Test the customer ID formatting function
   - For OAuth tokens, attempt to refresh the token and verify it worked

The token refresh test can help confirm that both OAuth and service account credentials are properly configured before using the server with Claude or Cursor.
   
If all tests complete successfully, your setup is working correctly and ready to use with Claude or Cursor.

---

## Contributing

Found a bug or have an idea for improvement? We welcome your input! Open an issue or submit a pull request on GitHub, or contact Ernesto Cohnen directly at [ernesto@ixigo.com](mailto:ernesto@ixigo.com).

---

## License

This project is licensed under the MIT License. See the [LICENSE](LICENSE) file for details.