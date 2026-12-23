# DeletePy - Auth0 User Management Tool

![CodeRabbit Pull Request Reviews](https://img.shields.io/coderabbit/prs/github/nikosalonen/deletepy?utm_source=oss&utm_medium=github&utm_campaign=nikosalonen%2Fdeletepy&labelColor=171717&color=FF570A&link=https%3A%2F%2Fcoderabbit.ai&label=CodeRabbit+Reviews)

A comprehensive Python tool for managing Auth0 users with support for bulk operations across development and production environments. DeletePy provides safe, rate-limited operations for user management, session control, identity management, and domain validation with a modern modular architecture.

## Features

### Core User Operations

- **Delete users** - Permanently remove users from Auth0 with all associated data
- **Block users** - Prevent users from logging in while preserving their data
- **Revoke sessions** - Force logout from all active sessions (Enterprise plan required)
- **Revoke application grants** - Invalidate all authorized applications and refresh tokens
- **Rotate passwords** - Set a new random password, on its own or as part of a block or revoke

### Advanced Operations

- **Identity unlinking** (`unlink-social-ids`) - Smart social identity management:
  - Unlinks social identities from multi-identity users
  - Deletes users with only the matching social identity
  - Can be limited to one provider with `--provider`
  - Skips users whose main identity is a database (username and password) account
- **Revoke-only mode** (`revoke-grants-only`) - Revoke sessions and grants without blocking/deleting
- **Block status checking** (`check-unblocked`) - Identify users who are not currently blocked
- **Password rotation** (`users rotate-password`) - Set a new random password without revoking sessions or grants
- **Domain validation** (`check-domains`) - Check email domains against the allowed or blocked domains you give
- **Data export** (`export-last-login`) - Export user last login data to timestamped CSV files
- **Email fetching** (`fetch-emails`) - Fetch email addresses for given Auth0 user IDs and export to CSV
- **Credential testing** (`doctor`) - Validate Auth0 API credentials and permissions

### Dry-Run Preview

- **Safe preview mode** (`--dry-run`) - Preview what would happen without executing operations
- **Comprehensive analysis** - Shows success rates, potential issues, and user categorization
- **User state detection** - Identifies already blocked users, invalid IDs, and API errors
- **Multiple user detection** - Warns about emails with multiple Auth0 accounts
- **Smart categorization** - For social unlink operations, shows what would be deleted vs unlinked
- **Interactive confirmation** - After preview, choose whether to proceed with actual operation
- **Error resilience** - Preview continues even if some API calls fail, showing partial results

### Input & Safety Features

- **Multiple input formats** - Support for Auth0 user IDs, email addresses, or social media IDs
- **CSV preprocessing** - Convert multi-column CSV files to single-column input using cleanup utilities
- **Email resolution** - Automatically resolve emails to Auth0 user IDs with multi-user detection
- **Environment separation** - Separate development and production configurations
- **Production safeguards** - Explicit confirmation required for production operations
- **Advanced rate limiting** - Built-in delays to respect Auth0 API limits
- **Progress tracking** - Real-time progress indicators for bulk operations
- **Graceful shutdown** - Handle interruption signals safely
- **Memory efficient** - Generator-based file processing for large datasets
- **Robust error handling** - Comprehensive exception handling with detailed error reporting

### Checkpoint & Recovery

- **Automatic checkpointing** - All operations create recovery points automatically
- **Interruption recovery** - Resume operations from exactly where they left off
- **Progress preservation** - Never lose work on large datasets or long-running operations
- **Production ready** - Robust handling of network failures, system restarts, and interruptions
- **Zero configuration** - Works automatically without any setup or maintenance

## Architecture

DeletePy follows a modern modular architecture for maintainability and scalability:

```text
deletepy/
├── src/
│   └── deletepy/
│       ├── cli/                 # Command-line interface
│       │   ├── main.py          # Click-based CLI entry point
│       │   ├── commands.py      # Operation handlers
│       │   └── validators.py    # Argument validation
│       ├── core/                # Core functionality
│       │   ├── auth.py          # Auth0 authentication
│       │   ├── auth0_client.py  # Unified Auth0 API client
│       │   ├── config.py        # Configuration management
│       │   └── exceptions.py    # Custom exceptions
│       ├── operations/          # Business operations
│       │   ├── user_ops.py      # Core user operations
│       │   ├── batch_ops.py     # Batch processing & social ID search
│       │   ├── export_ops.py    # Export functionality
│       │   └── domain_ops.py    # Domain checking
│       ├── utils/               # Utilities
│       │   ├── file_utils.py    # File operations
│       │   ├── display_utils.py # Progress/output formatting
│       │   ├── request_utils.py # Batch processing utilities
│       │   └── auth_utils.py    # Authentication utilities
│       └── models/              # Data models
├── tests/                       # Test suite
├── legacy files (main.py, etc.) # Backward compatibility
└── pyproject.toml              # Modern Python packaging
```

### Key Benefits

- **Modular design** - Clear separation of concerns for easier maintenance
- **Type safety** - Comprehensive type hints throughout the codebase
- **Modern CLI** - Click-based command-line interface with better UX
- **Backward compatibility** - Legacy CLI still works with deprecation warnings
- **Test coverage** - Comprehensive test suite with module-based mocking

## Prerequisites

- **Python 3.11+** - The tool requires Python 3.11 or higher
- **[uv](https://docs.astral.sh/uv/)** - Fast Python package installer and resolver (recommended)
- Auth0 account with appropriate API permissions
- Auth0 Management API access

### Installing uv

uv is an extremely fast Python package installer and resolver, written in Rust. It's the recommended way to manage DeletePy. **Bonus:** uv can also automatically download and manage Python versions for you!

**For macOS (easiest with Homebrew):**

```bash
brew install uv
```

**For macOS/Linux (standalone installer):**

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**For Windows:**

```powershell
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
```

**Alternative methods:**

- With pip: `pip install uv`

See [uv documentation](https://docs.astral.sh/uv/getting-started/installation/) for more options.

### Python Version Management

**With uv (recommended):**

uv can automatically download and manage Python versions for you:

```bash
# List available Python versions
uv python list

# Install a specific Python version (e.g., Python 3.14)
uv python install 3.14

# Install the minimum required version
uv python install 3.11

# Use a specific Python version when creating the environment
uv sync --python 3.14 --extra dev
```

**Alternative version managers:**

If you prefer traditional version managers:

- **macOS:** [pyenv](https://github.com/pyenv/pyenv) or [Homebrew](https://brew.sh/) (`brew install python`)
- **Windows:** [pyenv-win](https://github.com/pyenv-win/pyenv-win) or [Python.org](https://www.python.org/downloads/)
- **Linux:** [pyenv](https://github.com/pyenv/pyenv) or [asdf](https://asdf-vm.com/)

## Installation

### Quick Start with uv (Recommended)

```bash
# Clone the repository
git clone https://github.com/nikosalonen/deletepy
cd deletepy

# (Optional) Install a specific Python version with uv
uv python install 3.14

# Install dependencies with uv (creates .venv automatically)
uv sync --extra dev

# Or use a specific Python version
uv sync --python 3.14 --extra dev

# Verify setup
uv run deletepy doctor dev
```

**That's it!** You can now use `uv run deletepy` for all commands.

### Using Makefile (Recommended)

The Makefile provides convenient shortcuts for common tasks:

```bash
# Install dependencies
make sync-dev          # Install with dev dependencies (recommended)
make sync              # Install production dependencies only

# Run the tool
make run ARGS="doctor dev"
make run ARGS="users block users.txt dev --dry-run"

# Development tasks
make test              # Run tests
make lint              # Check code quality
make format            # Format code
make type-check        # Run type checking
make check-all         # Run all quality checks

# Upgrade dependencies
make upgrade           # Upgrade all dependencies and sync
```

### Alternative: Traditional pip Installation

If you prefer not to use uv, you can still use pip:

1. Clone the repository and create virtual environment:

   ```bash
   git clone https://github.com/nikosalonen/deletepy
   cd deletepy
   python3 -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```

2. Install in development mode:

   ```bash
   pip install -e ".[dev]"
   ```

### Logging Configuration

DeletePy defaults to Rich-powered console logging when available. You can control logging via environment variables:

```bash
# Log level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
export DELETEPY_LOG_LEVEL=INFO

# Log format (rich [default], console, detailed, json)
export DELETEPY_LOG_FORMAT=rich

# Use structured JSON logging
export DELETEPY_LOG_STRUCTURED=false
```

See `docs/LOGGING.md` for full details.

### Environment Configuration

Create a `.env` file with your Auth0 credentials:

```bash
# Production credentials
AUTH0_CLIENT_ID=your_prod_client_id_here
AUTH0_CLIENT_SECRET=your_prod_client_secret_here
AUTH0_DOMAIN=your_auth0_domain_here
URL=your_custom_domain_here

# Development credentials
DEV_AUTH0_CLIENT_ID=your_dev_client_id_here
DEV_AUTH0_CLIENT_SECRET=your_dev_client_secret_here
DEV_AUTH0_DOMAIN=your_dev_auth0_domain_here
DEV_URL=your_dev_custom_domain_here
```

There's also a `.env.example` file that you can use as a template.

A value in `.env` wins over an exported shell variable with the same name. DeletePy uses the `.env` file in the current folder, or else the closest one above its own code.

## Usage

### Command Line Interface

All commands can be run with `uv run deletepy` or directly as `deletepy` if you've activated the virtual environment.

**With uv (recommended):**

```bash
# Check authentication configuration
uv run deletepy doctor [dev|prod]

# Check if specified users are unblocked
uv run deletepy check-unblocked users.txt [dev|prod]

# Check email domains for specified users
uv run deletepy check-domains users.txt [dev|prod] --blocked example.com [--allowed DOMAIN]

# Export user last_login data to CSV
uv run deletepy export-last-login emails.txt [dev|prod] [--connection CONNECTION]

# Fetch email addresses for given user IDs and export to CSV
uv run deletepy fetch-emails user_ids.txt [dev|prod]

# Find users by social media IDs (unlinks identities or deletes users)
uv run deletepy unlink-social-ids social_ids.txt [dev|prod] [--provider PROVIDER] [--dry-run]

# User management operations
uv run deletepy users block users.txt [dev|prod] [--rotate-password] [--dry-run]
uv run deletepy users delete users.txt [dev|prod] [--dry-run]
uv run deletepy users revoke-grants-only users.txt [dev|prod] [--rotate-password] [--dry-run]
uv run deletepy users rotate-password users.txt [dev|prod] [--dry-run]
```

**With Makefile:**

```bash
# Run any command using make
make run ARGS="doctor dev"
make run ARGS="users block users.txt dev --dry-run"
make run ARGS="export-last-login emails.txt prod"
```

**Direct (if virtual environment is activated):**

```bash
deletepy doctor dev
deletepy users block users.txt dev --dry-run
```

### Exit Codes

| Code | Meaning |
|------|---------|
| `0` | Every user was handled, or you declined a prompt |
| `1` | At least one user failed or could not be looked up, the run stopped early, or the command could not run. A dry run follows the same rule |
| `2` | The command line was not valid |

Lines that are skipped don't change the exit code. These are emails without an account, malformed IDs and emails with several accounts. The summary lists them.

A user ID that doesn't exist counts as a failure in `users delete`, `users block` and `users rotate-password`. So does an email whose account has an ID that DeletePy can't handle.

## Checkpoint System

DeletePy includes a comprehensive checkpoint system that automatically creates recovery points for all major operations. This ensures you can safely resume interrupted operations and never lose progress on large datasets.

### Automatic Checkpointing

**All operations now use checkpoints by default** - no additional configuration needed:

```bash
# These operations automatically create checkpoints
deletepy users delete large_dataset.txt prod
deletepy export-last-login emails.txt dev
deletepy check-unblocked users.txt prod
deletepy unlink-social-ids social_ids.txt dev
```

**Benefits:**

- ✅ **Interruption Safe** - Safely handle Ctrl+C, network failures, or system restarts
- ✅ **Progress Preservation** - Never lose work on large operations
- ✅ **Automatic Resume** - Operations can be resumed from exactly where they left off
- ✅ **Production Ready** - Robust handling of long-running operations
- ✅ **Zero Configuration** - Works automatically without any setup

### Managing Checkpoints

#### List Checkpoints

```bash
# List all checkpoints
deletepy checkpoint list

# List with detailed information
deletepy checkpoint list --details

# Filter by operation type
deletepy checkpoint list --operation-type export-last-login
deletepy checkpoint list --operation-type batch-delete

# Filter by status
deletepy checkpoint list --status active
deletepy checkpoint list --status completed
deletepy checkpoint list --status failed

# Filter by environment
deletepy checkpoint list --env prod
deletepy checkpoint list --env dev

# Combine filters
deletepy checkpoint list --status active --env prod --details
```

#### Resume Operations

```bash
# Resume from a specific checkpoint
deletepy checkpoint resume checkpoint_20241217_142830_export_last_login_dev

# Replace the items that are left with the ones in another file
deletepy checkpoint resume checkpoint_id --input-file new_users.txt
```

`--input-file` drops the items that are still waiting in the checkpoint and processes the new file's lines instead. It shows both counts and asks before it does so. It is refused for `unlink-social-ids`, because the users already found for the old file would still be changed. Start a new run with the new file instead.

**Resume Examples:**

```bash
# Export operation was interrupted
$ deletepy export-last-login emails.txt dev
Processed 1,500/5,000 emails...
^C Operation interrupted. Resume with:
  deletepy checkpoint resume checkpoint_20241217_142830_export_last_login_dev

# Resume the export
$ deletepy checkpoint resume checkpoint_20241217_142830_export_last_login_dev
Resuming export_last_login operation from checkpoint...
Resuming from email 1,501/5,000...
```

#### Checkpoint Details

```bash
# Show detailed information about a specific checkpoint
deletepy checkpoint details checkpoint_20241217_142830_export_last_login_dev
```

**Sample Output:**

```text
📋 Checkpoint Details
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

🆔 Checkpoint ID: checkpoint_20241217_142830_export_last_login_dev
📊 Operation: export_last_login
🔄 Status: active
🌍 Environment: dev
📅 Created: 2024-12-17 14:28:30
🔄 Updated: 2024-12-17 14:35:15
📁 Input File: /path/to/emails.txt
📄 Output File: users_last_login_20241217_142830.csv

📈 Progress Information
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🎯 Completion: 30.0% (1,500/5,000 items)
✅ Success Rate: 95.5% (1,433/1,500 processed)
📦 Current Batch: 30/100
📋 Batch Size: 50

📊 Processing Results
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
✅ Processed: 1,433
⏭️  Skipped: 45
❌ Errors: 22
🔍 Not Found: 35
👥 Multiple Users: 10

▶️ Resumable: Yes
```

### Checkpoint Cleanup

#### Clean Completed Checkpoints

```bash
# Clean all completed checkpoints (regardless of age)
deletepy checkpoint clean --completed

# Preview what would be cleaned
deletepy checkpoint clean --completed --dry-run
```

#### Clean Failed Checkpoints

```bash
# Clean only failed checkpoints
deletepy checkpoint clean --failed

# Preview what would be cleaned
deletepy checkpoint clean --failed --dry-run
```

#### Clean Old Checkpoints

```bash
# Clean checkpoints older than 30 days (default)
deletepy checkpoint clean

# Clean checkpoints older than 7 days
deletepy checkpoint clean --days-old 7

# Preview cleanup
deletepy checkpoint clean --days-old 14 --dry-run
```

#### Clean All Checkpoints (Use with Caution)

```bash
# Clean ALL checkpoints - use with extreme caution
deletepy checkpoint clean --all

# Preview before cleaning all
deletepy checkpoint clean --all --dry-run
```

#### Delete Specific Checkpoint

```bash
# Delete a specific checkpoint with confirmation
deletepy checkpoint delete-checkpoint checkpoint_20241217_142830_export_last_login_dev

# Delete without confirmation prompt
deletepy checkpoint delete-checkpoint checkpoint_id --confirm
```

### When Checkpoints Are Created

Checkpoints are automatically created for these operations:

| Operation | Checkpoint Type | Use Case |
|-----------|----------------|----------|
| `deletepy users delete` | `batch_delete` | User deletion operations |
| `deletepy users block` | `batch_block` | User blocking operations |
| `deletepy users revoke-grants-only` | `batch_revoke_grants` | Grant/session revocation |
| `deletepy users rotate-password` | `batch_rotate_password` | Password rotation |
| `deletepy export-last-login` | `export_last_login` | Data export operations |
| `deletepy fetch-emails` | `fetch_emails` | Email fetching operations |
| `deletepy check-unblocked` | `check_unblocked` | Status checking operations |
| `deletepy unlink-social-ids` | `social_unlink` | Identity management operations |

### Storage and File Management

- **Location**: Checkpoints are stored in `.checkpoints/` directory
- **Format**: JSON files with structured metadata and progress tracking
- **Backups**: Automatic backup files created during updates (`.backup` extension). If a checkpoint can't be read, its backup is used. A damaged checkpoint never replaces its backup
- **No checkpoint, no changes**: A run makes no changes before its first checkpoint is saved. It stops as soon as a later save fails, for example when the disk is full
- **Exports**: A resumed export first removes rows that were written after the last save, so no user is in the CSV file twice. If you edited the file in the meantime, nothing is removed and a warning is shown
- **Changed checkpoints**: A resume stops if another run changed the checkpoint while you were answering its questions
- **Older versions**: A checkpoint saved by this version can't be resumed with an older one. Checkpoints from older versions can still be resumed
- **Cleanup**: Automatic cleanup of backup files when checkpoints are deleted
- **Size**: Checkpoint files are typically small (1-10KB) but scale with dataset size

### Advanced Features

#### Production Safety with Checkpoints

- Checkpoints preserve environment information to prevent cross-environment resume
- Production checkpoints require the same safety confirmations when resumed. An export asks again only if `--input-file` gives it other users
- Failed production operations can be safely resumed after fixing underlying issues

#### Error Recovery

- Failed operations create checkpoints with error details for debugging
- Resume operations can handle partial failures and continue processing
- Graceful handling of network issues and API errors
- An access token that Auth0 refuses is renewed, as often as needed. If Auth0 refuses the new one too, the run stops and can be resumed

#### Performance Optimization

- Batch processing state is preserved across interruptions
- Optimal batch sizes are maintained when resuming
- Rate limiting state is reset appropriately on resume

## Preparing Input Files

### CSV Cleanup Utility

If you have a CSV file with columns like `ip,userId,userName,user_name_prefix,user_name_suffix`, use the built-in cleanup-csv command:

```bash
# Basic cleanup
deletepy cleanup-csv

# With specific output type
deletepy cleanup-csv --output-type=email
deletepy cleanup-csv --output-type=username
deletepy cleanup-csv --output-type=user_id

# With environment for Auth0 API resolution
deletepy cleanup-csv ids.csv dev --output-type=email
deletepy cleanup-csv ids.csv prod --output-type=username
```

**Enhanced Features:**

- **Output type control** - Specify identifier type: `user_id`, `email`, or `username`
- **Smart column detection** - Automatically finds the best column
- **Plain lists** - A file without a header is read as a list of users. The first line is only skipped if it has a known column name, such as `user_id` or `email`, and no user ID or email. If lines have several values, the first column with user IDs or emails is used for the whole file
- **Auth0 API integration** - Resolves emails and encoded usernames when environment is specified
- **Nothing is guessed with an environment** - A value that matches no user or several users, or whose lookup fails, is kept as it is and listed. The command then exits with code 1. If Auth0 refuses the access token midway, the values converted so far are still written
- **Encoded usernames without an environment** - `jane_at_example.com` and `jane__example.com` become `jane@example.com`. This is a guess, because the address can belong to someone else, so the changed values are listed for you to check
- **Empty cells** - If the chosen column is empty, the row's `user_id` is looked up instead. A row without either is listed by its line number, and the command exits with code 1
- **Rate limiting** - Proper API call throttling to prevent 429 errors

### Input File Formats

1. **User Management Files** - Auth0 user IDs or email addresses:

   ```text
   auth0|123456789
   apple|001234.0a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d.1234
   samlp|my-saml-connection|john.doe@example.com
   user@example.com
   ```

   A user ID is `provider|identifier`. The identifier may contain letters, numbers and `- _ . @ + : =`. Enterprise and custom connections add a second pipe and a connection name, as in `samlp|my-connection|john@example.com`, `oidc|connection|id` or `oauth2|connection|id`. IDs with an empty segment, such as `auth0||x`, are rejected. A line that contains a `|` is always read as a user ID, even if it also contains an `@`.

2. **Social ID Files** - Social media IDs for identity management:

   ```text
   10157490928027692
   115346286307134396784
   ```

3. **Email Files** - Email addresses for domain checking or export:

   ```text
   user1@example.com
   user2@company.org
   ```

4. **User ID Files** - Auth0 user IDs for email fetching:

   ```text
   auth0|123456789
   google-oauth2|987654321
   facebook|555666777
   ```

## Operation Details

### Social Identity Management (`unlink-social-ids`)

DeletePy provides sophisticated social identity management:

- **Single Identity Users**: Users with only the matching social identity are deleted entirely
- **Multi-Identity Users**: Only the matching social identity is unlinked, preserving the user account
- **Detached Identity Cleanup**: After unlinking, if a user has no remaining identities, the user is automatically deleted
- **Detached Social User Deletion**: Separate user accounts that have the unlinked social ID as their primary identity are automatically deleted
- **Provider Filter**: Providers hand out IDs independently, so the same number can belong to different people at Facebook and GitHub. Use `--provider facebook` to match only one provider. Without it, the run warns when an ID matches accounts at several providers.
- **Database Accounts**: An ID that only matches a database account is never deleted or unlinked
- **Protected Users**: Multi-identity users whose main identity is a database (username and password) account are skipped, and their social identity stays linked. This works whatever the database connection is named. The run lists these users as a warning.
- **Renamed Connections**: Unlinking uses the identity's provider (e.g. `google-oauth2`), so social connections with custom names work too
- **Production Safety**: After the lookups, the run shows how many users will be deleted and unlinked, and you type `unlink` to go ahead
- **Checked Again Before a Delete**: Each user is fetched right before the delete. A user who has linked another identity since the search is kept and listed as a failure
- **Failed Changes**: Users that could not be deleted or unlinked are listed at the end and in `deletepy checkpoint details`. Run the command again with their social IDs to retry

Example workflow:

1. Provide a file with social media IDs (Facebook, Google, LinkedIn, etc.)
2. DeletePy searches Auth0 for users with those identities
3. Categorizes users based on their identity configuration
4. Performs safe unlinking or deletion based on user type
5. Automatically deletes users who become orphaned (no remaining identities) after unlinking
6. Searches for and deletes any separate user accounts that have the unlinked social ID as their primary identity

### Domain Checking (`check-domains`)

```bash
# Which users have an email at one of these domains?
deletepy check-domains users.txt dev --blocked mailinator.com --blocked example.org

# Which users have an email outside our own domain?
deletepy check-domains users.txt prod --allowed example.com
```

1. Fetches the email address of each user ID in the input file. Email addresses in the file are used as they are
2. Compares each domain with the `--allowed` and `--blocked` lists. At least one of them is required
3. Prints the counts and lists every blocked email
4. Lists the users that could not be looked up, and then exits with code 1
5. Changes no users. To act on blocked domains, run `users block` or `users revoke-grants-only` on those users

### Password Rotation (`users rotate-password`)

1. Sets a new random password for each user in the input file
2. Doesn't show or save the new passwords, so users must reset their password to log in again
3. Skips and lists users without a database account, such as social logins. They have no password
4. Doesn't revoke sessions or grants. To do that too, use `users revoke-grants-only --rotate-password`, or `users block --rotate-password`
5. Writes users whose password could not be changed to a retry file and exits with code 1

### Data Export (`export-last-login`)

1. Processes email addresses from input file in configurable batches
2. Resolves emails to Auth0 user IDs with comprehensive error handling
3. Fetches user details including last_login timestamps
4. Exports to timestamped CSV with columns: email, user_id, last_login, created_at, updated_at, status
5. Writes at least one row for every valid input line. Repeated lines count once, and invalid emails are skipped with a message. The status is `Found`, `Not Found` or `Error (see logs)`, and an email with several accounts gets a row for each
6. Automatic batch size optimization based on dataset size

### Email Fetching (`fetch-emails`)

1. Processes Auth0 user IDs from input file in configurable batches
2. Fetches email addresses for each user ID with comprehensive error handling
3. Exports to timestamped CSV with columns: user_id, email, status
4. The status is `Found`, `Not Found` or `Error (see logs)`
5. Automatic batch size optimization based on dataset size
6. Supports checkpoint recovery for interrupted operations

### Dry-Run Preview Operations

DeletePy includes comprehensive dry-run preview functionality for all destructive operations:

#### User Operations Preview (`--dry-run`)

```bash
# Preview blocking users
deletepy users block users.txt dev --dry-run

# Preview deleting users
deletepy users delete users.txt prod --dry-run

# Preview revoking grants
deletepy users revoke-grants-only users.txt dev --dry-run

# Preview rotating passwords
deletepy users rotate-password users.txt dev --dry-run
```

**Preview Information Includes:**

- **Success Analysis**: Number of users that would be processed successfully
- **Success Rate**: Percentage of successful operations
- **User Categorization**:
  - ✅ Valid users that would be processed
  - ⚠️ Users that are already blocked. A block run processes them again: it revokes their sessions and grants
  - ⚠️ Users without a password, for `rotate-password`
  - ❌ Invalid user IDs or malformed identifiers
  - ❌ Users not found (emails that don't exist in Auth0)
  - ⚠️ Emails with multiple users (requires manual resolution)
  - ❌ API errors or network issues
- **Detailed User Information**: Connection type, current blocked status, last login
- **Interactive Confirmation**: Choose whether to proceed after preview
- **Incomplete Previews**: If a lookup fails, the preview says how many users are missing from it, and exits with code 1 unless you go on to the real run

#### Social Unlink Preview (`--dry-run`)

```bash
# Preview social identity operations
deletepy unlink-social-ids social_ids.txt dev --dry-run
```

**Social Preview Shows:**

- **Users to Delete**: Users where the social ID is their only/main identity
- **Identities to Unlink**: Users with multiple identities where only the social identity will be removed
- **Protected Users**: Multi-identity users whose main identity is a database account (will be skipped)
- **Detailed Reasoning**: Why each user falls into their category
- **Operation Counts**: Total numbers for each type of operation

#### Preview Benefits

1. **Risk Reduction**: See exactly what will happen before execution
2. **Data Validation**: Identify invalid inputs or missing users early
3. **Scope Verification**: Confirm you're targeting the right users
4. **Error Detection**: Find API issues or authentication problems before bulk operations
5. **Performance Estimation**: Understand how long the actual operation will take
6. **Compliance**: Review operations for audit trails in sensitive environments

### Production Safety

Every production prompt looks the same. It names the tenant (Auth0 domain), says what will happen and to how many users, and lists enabled flags such as `--rotate-password`:

```text
PRODUCTION (tenant: your-tenant.eu.auth0.com)
Delete 120 users
  - Each user is removed from Auth0 with all their data.
  - This cannot be undone.
Type 'delete' to continue, or press Enter to cancel:
```

- **Changes need a typed word**: `block`, `delete`, `revoke` (for `revoke-grants-only`), `rotate` (for `rotate-password`) or `unlink`. Any other answer cancels, so a quick `y` or `yes` can't approve a production change. The same prompt appears after a `--dry-run` preview and when you resume a production checkpoint.
- **Exports ask y/N**: `export-last-login` and `fetch-emails` don't change users, so in production they show the summary and ask a yes/no question.
- **One prompt per run**: `unlink-social-ids` asks once, after the lookups, with the exact number of deletions and unlinks.
- **Safe to back out**: Ctrl-C, Ctrl-D or a closed input at any prompt cancels cleanly. Unclear answers to y/N questions are asked again.
- Separate credential sets prevent accidental cross-environment operations.
- **Dry-run recommended** for all production operations.

## API Permissions

The tool requires appropriate Auth0 Management API scopes:

- `read:users` - for user lookups and identity management
- `read:sessions` - for listing a user's sessions before revoking them
- `delete:users` - for user deletion
- `update:users` - for user blocking and password rotation
- `delete:sessions` - for session revocation (Enterprise plan)
- `delete:grants` - for application grant revocation

## Development

### Setup Development Environment

```bash
# Install with development dependencies
uv sync --extra dev

# Or using make
make sync-dev
```

### Running Tests

```bash
# Run all tests (with uv)
uv run pytest

# Or using make (automatically uses uv if available)
make test

# Run with coverage
make test-coverage

# Run specific test file
uv run pytest tests/test_auth.py
```

### Code Quality

```bash
# Format code
make format
# or: uv run ruff format src/ tests/

# Lint code
make lint
# or: uv run ruff check src/ tests/

# Fix auto-fixable issues
make lint-fix
# or: uv run ruff check src/ tests/ --fix

# Type checking
make type-check
# or: uv run mypy src/

# Run all quality checks
make check-all
```

### Pre-commit Hooks

```bash
# Install pre-commit hooks
make install-pre-commit
# or: uv run pre-commit install

# Update hooks
make update-pre-commit
# or: uv run pre-commit autoupdate
```

## Technical Notes

### Rate Limiting & Performance

- Advanced rate limiting with exponential backoff prevents API throttling
- Memory-efficient generator-based processing for large datasets
- Automatic batch size optimization for export operations
- Graceful handling of interruption signals

### Error Handling

- Comprehensive exception hierarchy for structured error handling
- Detailed error reporting with color-coded output
- Automatic cleanup of temporary files
- Multiple user detection for email addresses with connection details

### Session & Grant Management

- **Session revocation** logs users out of all Auth0 SSO/browser sessions. Every page of the session list is fetched, so users with many sessions are fully logged out.
- **Grant revocation** invalidates all refresh tokens and prevents new access tokens
- **Access tokens** already issued remain valid until they expire
- Grant revocation now handles refresh token invalidation automatically
- **Partial blocks are reported**: if `users block` blocks a user but can't revoke a session or the grants, the summary lists the user under "Blocked, but revocation incomplete". These users are added to the retry file. Re-running block on them is safe and retries the revocation.
- `revoke-grants-only` lists a user as failed if any session or the grants could not be revoked.
- **Lock out first**: a block, and a password change with `--rotate-password`, happens before sessions and grants are revoked. Otherwise a user could log in again in between and keep the new session.
- **Failed password rotations are reported**: with `--rotate-password`, a user whose password could not be changed is listed, added to the retry file, and makes the run exit with code 1.
- **Unclear answers count as failures**: if Auth0's response has no session list, or doesn't say which identities a user has, the user is reported as failed.

## Migration from Legacy CLI

The legacy CLI (`main.py`) continues to work with deprecation warnings. To migrate to the modern CLI:

1. Replace `python main.py` with `deletepy`
2. Use the new command structure with subcommands
3. Update any scripts or automation to use the new syntax

## Contributing

1. Follow the established module boundaries
2. Maintain test coverage at 100%
3. Use type hints throughout
4. Follow the function complexity guidelines (max 50 lines per function)
5. Run code quality checks before submitting PRs

## License

[Add your license information here]
