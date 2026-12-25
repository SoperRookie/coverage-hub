-- 适用于版本 0004。
CREATE TABLE IF NOT EXISTS hub_settings (
    `key` VARCHAR(80) NOT NULL,
    service_id INTEGER,
    revision INTEGER NOT NULL,
    `value` JSON NOT NULL,
    CONSTRAINT pk_hub_settings PRIMARY KEY (`key`),
    CONSTRAINT fk_hub_settings_service_id_services FOREIGN KEY (service_id)
        REFERENCES services(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

UPDATE alembic_version SET version_num='0005' WHERE version_num='0004';
