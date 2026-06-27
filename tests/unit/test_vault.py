"""
Unit tests for the simplified credit vault.
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

import os
import pytest
from unittest.mock import MagicMock, patch

@pytest.mark.anyio
async def test_get_active_key_fallback_env():
    from dex.scraping.vault import get_active_key, invalidate_key_cache
    invalidate_key_cache()
    
    # Mock supabase client query returning empty data to force env fallback
    mock_db = MagicMock()
    mock_db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
    
    with patch("dex.scraping.vault.get_client", return_value=mock_db):
        with patch.dict(os.environ, {"CEREBRAS_API_KEY": "test-env-key-123"}):
            key = await get_active_key("cerebras")
            assert key == "test-env-key-123"

@pytest.mark.anyio
async def test_get_active_key_db_priority():
    from dex.scraping.vault import get_active_key, invalidate_key_cache
    invalidate_key_cache()

    # Mock database returning a key
    mock_db = MagicMock()
    mock_db.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"api_key": "db-key-456"}]

    with patch("dex.scraping.vault.get_client", return_value=mock_db):
        with patch.dict(os.environ, {"CEREBRAS_API_KEY": "test-env-key-123"}):
            key = await get_active_key("cerebras")
            assert key == "db-key-456"
