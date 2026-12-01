-- Add Polymarket US API credentials while retaining legacy international wallet records.
ALTER TABLE app_exchange_connections
    DROP CONSTRAINT IF EXISTS app_exchange_connections_provider_check;
ALTER TABLE app_exchange_connections
    DROP CONSTRAINT IF EXISTS app_exchange_connections_check;
ALTER TABLE app_exchange_connections
    ADD CONSTRAINT app_exchange_connections_provider_check
    CHECK (provider IN ('polymarket','polymarket_us','kalshi'));
ALTER TABLE app_exchange_connections
    ADD CONSTRAINT app_exchange_connections_check
    CHECK (
      (provider='polymarket' AND wallet_address IS NOT NULL AND api_key_id_ciphertext IS NULL AND private_key_ciphertext IS NULL)
      OR
      (provider IN ('polymarket_us','kalshi') AND wallet_address IS NULL AND api_key_id_ciphertext IS NOT NULL AND private_key_ciphertext IS NOT NULL)
    );
