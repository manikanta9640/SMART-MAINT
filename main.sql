
USE SmartMaint;
GO

-- 1. Asset Master Data

IF OBJECT_ID('dbo.assets', 'U') IS NULL
CREATE TABLE dbo.assets (
    asset_id VARCHAR(50) PRIMARY KEY,
    asset_name VARCHAR(150) NOT NULL,
    asset_type VARCHAR(100) NOT NULL,
    production_line VARCHAR(100) NOT NULL,
    criticality_tier VARCHAR(20) NOT NULL
        CHECK (criticality_tier IN 
        ('Critical', 'High', 'Medium', 'Low')),
    criticality_weight FLOAT NOT NULL,
    downtime_cost_per_hour DECIMAL(18,2) NOT NULL,
    install_date DATE NOT NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'Operational'
);
GO

-- 2. Canonical Spare Parts Inventory

IF OBJECT_ID('dbo.spare_parts', 'U') IS NULL
CREATE TABLE dbo.spare_parts (
    part_id VARCHAR(50) PRIMARY KEY,
    canonical_name VARCHAR(200) NOT NULL UNIQUE,
    category VARCHAR(100) NOT NULL,
    stock_on_hand INT NOT NULL DEFAULT 0,
    open_po_qty INT NOT NULL DEFAULT 0,
    reorder_point INT NOT NULL DEFAULT 0,
    safety_stock INT NOT NULL DEFAULT 0,
    unit_cost DECIMAL(18,2) NOT NULL,
    carrying_cost_pct FLOAT NOT NULL DEFAULT 0.20,
    abc_class CHAR(1) CHECK (abc_class IN ('A','B','C')),
    ved_class CHAR(1) CHECK (ved_class IN ('V','E','D'))
);
GO

-- 3. Duplicate Item Name Normalization Mapping

IF OBJECT_ID('dbo.part_aliases', 'U') IS NULL
CREATE TABLE dbo.part_aliases (
    alias_id INT IDENTITY(1,1) PRIMARY KEY,
    raw_name VARCHAR(200) NOT NULL UNIQUE,
    canonical_part_id VARCHAR(50) NOT NULL,
    match_confidence FLOAT NOT NULL,
    FOREIGN KEY (canonical_part_id)
        REFERENCES dbo.spare_parts(part_id)
);
GO

-- 4. Asset-to-Spare-Part Mapping

IF OBJECT_ID('dbo.asset_spare_parts', 'U') IS NULL
CREATE TABLE dbo.asset_spare_parts (
    asset_id VARCHAR(50) NOT NULL,
    part_id VARCHAR(50) NOT NULL,
    qty_per_replacement INT NOT NULL DEFAULT 1,
    is_critical_for_asset BIT NOT NULL DEFAULT 0,
    PRIMARY KEY (asset_id, part_id),
    FOREIGN KEY (asset_id)
        REFERENCES dbo.assets(asset_id),
    FOREIGN KEY (part_id)
        REFERENCES dbo.spare_parts(part_id)
);
GO

-- 5. Vendors and Lead Times

IF OBJECT_ID('dbo.vendors', 'U') IS NULL
CREATE TABLE dbo.vendors (
    vendor_id VARCHAR(50) PRIMARY KEY,
    vendor_name VARCHAR(150) NOT NULL,
    reliability_score FLOAT NOT NULL
        CHECK (reliability_score BETWEEN 0 AND 1)
);
GO

IF OBJECT_ID('dbo.vendor_parts', 'U') IS NULL
CREATE TABLE dbo.vendor_parts (
    vendor_id VARCHAR(50) NOT NULL,
    part_id VARCHAR(50) NOT NULL,
    avg_lead_time_days INT NOT NULL,
    lead_time_std_days FLOAT NOT NULL,
    delay_risk_factor FLOAT NOT NULL DEFAULT 1.0,
    unit_price DECIMAL(18,2) NOT NULL,
    is_preferred BIT NOT NULL DEFAULT 1,
    PRIMARY KEY (vendor_id, part_id),
    FOREIGN KEY (vendor_id)
        REFERENCES dbo.vendors(vendor_id),
    FOREIGN KEY (part_id)
        REFERENCES dbo.spare_parts(part_id)
);
GO

-- 6. Production Schedules

IF OBJECT_ID('dbo.production_schedules', 'U') IS NULL
CREATE TABLE dbo.production_schedules (
    schedule_id INT IDENTITY(1,1) PRIMARY KEY,
    asset_id VARCHAR(50) NOT NULL,
    schedule_date DATE NOT NULL,
    planned_runtime_hours FLOAT NOT NULL,
    load_intensity_pct FLOAT NOT NULL,
    is_bottleneck_shift BIT NOT NULL DEFAULT 0,
    FOREIGN KEY (asset_id)
        REFERENCES dbo.assets(asset_id)
);
GO

-- 7. Maintenance Work Orders

IF OBJECT_ID('dbo.work_orders', 'U') IS NULL
CREATE TABLE dbo.work_orders (
    work_order_id VARCHAR(50) PRIMARY KEY,
    asset_id VARCHAR(50) NOT NULL,
    maintenance_type VARCHAR(20) NOT NULL
        CHECK (maintenance_type IN
        ('Preventive', 'Corrective', 'Emergency')),
    activity_group VARCHAR(150) NOT NULL,
    created_at DATETIME2 NOT NULL,
    scheduled_or_completed_at DATETIME2 NOT NULL,
    status VARCHAR(20) NOT NULL
        CHECK (status IN
        ('Completed', 'Scheduled', 'In Progress')),
    downtime_hours FLOAT NOT NULL DEFAULT 0.0,
    maintenance_notes NVARCHAR(MAX) NOT NULL,
    is_synthetic_breakdown BIT NOT NULL DEFAULT 0,
    FOREIGN KEY (asset_id)
        REFERENCES dbo.assets(asset_id)
);
GO

IF OBJECT_ID('dbo.work_order_parts', 'U') IS NULL
CREATE TABLE dbo.work_order_parts (
    work_order_id VARCHAR(50) NOT NULL,
    part_id VARCHAR(50) NOT NULL,
    qty_used INT NOT NULL,
    PRIMARY KEY (work_order_id, part_id),
    FOREIGN KEY (work_order_id)
        REFERENCES dbo.work_orders(work_order_id),
    FOREIGN KEY (part_id)
        REFERENCES dbo.spare_parts(part_id)
);
GO

-- 8. Time-Series Equipment Readings

IF OBJECT_ID('dbo.equipment_readings', 'U') IS NULL
CREATE TABLE dbo.equipment_readings (
    reading_id INT IDENTITY(1,1) PRIMARY KEY,
    asset_id VARCHAR(50) NOT NULL,
    recorded_at DATETIME2 NOT NULL,
    vibration_mm_s FLOAT NOT NULL,
    temperature_c FLOAT NOT NULL,
    pressure_bar FLOAT NOT NULL,
    runtime_hours FLOAT NOT NULL,
    health_anomaly_flag BIT NOT NULL DEFAULT 0,
    FOREIGN KEY (asset_id)
        REFERENCES dbo.assets(asset_id)
);
GO

-- Create Indexes

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = 'idx_readings_asset_date'
    AND object_id = OBJECT_ID('dbo.equipment_readings')
)
CREATE INDEX idx_readings_asset_date
ON dbo.equipment_readings(asset_id, recorded_at);
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = 'idx_work_orders_asset_date'
    AND object_id = OBJECT_ID('dbo.work_orders')
)
CREATE INDEX idx_work_orders_asset_date
ON dbo.work_orders(asset_id, created_at);
GO

-- 9. AI Output: Maintenance Prioritization

IF OBJECT_ID('dbo.maintenance_priorities', 'U') IS NULL
CREATE TABLE dbo.maintenance_priorities (
    priority_id INT IDENTITY(1,1) PRIMARY KEY,
    asset_id VARCHAR(50) NOT NULL UNIQUE,
    computed_at DATETIME2 NOT NULL,
    failure_risk_score FLOAT NOT NULL,
    priority_score FLOAT NOT NULL,
    priority_rank INT NOT NULL,
    estimated_hours_required FLOAT NOT NULL,
    parts_readiness_status VARCHAR(20) NOT NULL
        CHECK (parts_readiness_status IN
        ('Ready', 'At Risk', 'Shortage')),
    recommended_action NVARCHAR(MAX) NOT NULL,
    explanation_text NVARCHAR(MAX) NOT NULL,
    explanation_factors_json NVARCHAR(MAX) NOT NULL,
    FOREIGN KEY (asset_id)
        REFERENCES dbo.assets(asset_id)
);
GO

-- 10. AI Output: Demand Forecasts and Alerts

IF OBJECT_ID('dbo.demand_forecasts_and_alerts', 'U') IS NULL
CREATE TABLE dbo.demand_forecasts_and_alerts (
    forecast_id INT IDENTITY(1,1) PRIMARY KEY,
    part_id VARCHAR(50) NOT NULL UNIQUE,
    computed_at DATETIME2 NOT NULL,
    horizon_days INT NOT NULL DEFAULT 30,
    scheduled_demand_qty FLOAT NOT NULL,
    predicted_unscheduled_qty FLOAT NOT NULL,
    total_predicted_demand FLOAT NOT NULL,
    effective_lead_time_days INT NOT NULL,
    days_of_supply FLOAT NOT NULL,
    projected_stockout_date DATE,
    shortage_alert_level VARCHAR(20) NOT NULL
        CHECK (shortage_alert_level IN
        ('Critical', 'Warning', 'Watch', 'Healthy')),
    recommended_reorder_qty INT NOT NULL,
    reorder_urgency VARCHAR(20) NOT NULL
        CHECK (reorder_urgency IN
        ('Emergency', 'Urgent', 'Routine', 'Hold')),
    estimated_holding_cost_saved DECIMAL(18,2)
        NOT NULL DEFAULT 0.0,
    explanation_text NVARCHAR(MAX) NOT NULL,
    explanation_factors_json NVARCHAR(MAX) NOT NULL,
    FOREIGN KEY (part_id)
        REFERENCES dbo.spare_parts(part_id)
);
GO

-- 11. App logins

IF OBJECT_ID('dbo.app_users', 'U') IS NULL
CREATE TABLE dbo.app_users (
    username VARCHAR(50) PRIMARY KEY,
    salt VARCHAR(32) NOT NULL,
    pwd_hash VARCHAR(128) NOT NULL,
    role VARCHAR(10) NOT NULL
);
GO
