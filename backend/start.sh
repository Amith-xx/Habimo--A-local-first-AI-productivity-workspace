#!/bin/sh
set -e

echo "Creating upload directories..."
mkdir -p /uploads/docs /uploads/avatars

echo "Running database migrations..."
alembic upgrade head

echo "Starting Habimo API..."
exec uvicorn app.main:app --host 0.0.0.0 --port 8000
