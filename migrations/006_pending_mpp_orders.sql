-- 006_pending_mpp_orders.sql
-- Tracks active and completed async MPP (Market Protection Pricing) limit exit orders.

CREATE TABLE IF NOT EXISTS pending_mpp_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL DEFAULT 1,
    position_id TEXT NOT NULL,
    position_key TEXT NOT NULL,
    broker TEXT NOT NULL,
    client_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    token TEXT DEFAULT '',
    exchange TEXT DEFAULT '',
    product_type TEXT DEFAULT '',
    transaction_type TEXT DEFAULT '',
    quantity INTEGER NOT NULL,
    avg_price REAL NOT NULL DEFAULT 0.0,
    instrument_type TEXT NOT NULL DEFAULT 'OPTSTK',
    broker_order_id TEXT NOT NULL,
    limit_price REAL NOT NULL,
    traded_price REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'PENDING',
    auto_chase INTEGER NOT NULL DEFAULT 1,
    chase_interval_sec INTEGER NOT NULL DEFAULT 30,
    modify_failures INTEGER NOT NULL DEFAULT 0,
    reason TEXT DEFAULT '',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_pending_mpp_status ON pending_mpp_orders(status);
CREATE INDEX IF NOT EXISTS idx_pending_mpp_pos_key ON pending_mpp_orders(position_key, status);
CREATE INDEX IF NOT EXISTS idx_pending_mpp_order_id ON pending_mpp_orders(broker_order_id);
