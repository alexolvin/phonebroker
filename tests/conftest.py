"""Pytest fixtures for phonebroker tests."""

import os

# Force-set (not setdefault) so tests are deterministic even when the outer
# environment already exports real PHONEBROKER_TOKEN_* values (e.g. the agent
# shell). init_token_map() reads os.environ, so the test tokens must win.
os.environ["PHONEBROKER_TOKEN_CLIENT_A"] = "test_token_client_a"
os.environ["PHONEBROKER_TOKEN_CLIENT_B"] = "test_token_client_b"
os.environ["PHONEBROKER_TOKEN_OWNER"] = "test_token_owner"
os.environ["PHONEBROKER_TOKEN_DIAG"] = "test_token_diag"
