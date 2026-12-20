set -e
echo "Step 1: Installing pnpm dependencies"
pnpm install

# Refuse stale installers/custom CA bundles; see docs/PYTHON_TRUST.md.
python3 apps/sernia_mcp/trust/check_python_trust.py --require-uv || exit 1

echo "Step 2: Setting up Python environment"
uv venv
source .venv/bin/activate
uv sync --locked -p python3.11

echo "Step 3: Preparing the locked development reader without fetching credentials"
uv sync --no-config --locked --script scripts/onepassword_dev.py -p 3.11

echo "Step 4: Installing standalone MCP dependencies"
uv sync --project apps/sernia_mcp --locked -p 3.11

echo "Step 5: Installing and starting PostgreSQL"
echo "Installing PostgreSQL 16..."
sudo apt-get update -qq
sudo apt-get install -y -qq postgresql-16 postgresql-contrib-16
echo "✓ PostgreSQL 16 installed"

echo "Starting PostgreSQL service..."
sudo service postgresql start
sleep 2
echo "✓ PostgreSQL service started"

echo "Creating portfolio user..."
sudo -u postgres psql -c "CREATE USER portfolio WITH PASSWORD 'portfolio' SUPERUSER;" 2>&1 && echo "✓ User created" || echo "⚠ User may already exist"

echo "Creating portfolio database..."
sudo -u postgres psql -c "CREATE DATABASE portfolio OWNER portfolio;" 2>&1 && echo "✓ Database created" || echo "⚠ Database may already exist"

echo "Step 6: Running database migrations"
uv run alembic upgrade head

echo "✓ Setup complete!"
