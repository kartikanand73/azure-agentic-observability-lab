# Claims. Versioning lets a job read the exact version it was created for.
resource "azurerm_storage_account" "claims" {
  name                            = "st${local.id}"
  resource_group_name             = azurerm_resource_group.lab.name
  location                        = azurerm_resource_group.lab.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  shared_access_key_enabled       = false
  allow_nested_items_to_be_public = false
  tags                            = local.tags

  blob_properties {
    versioning_enabled = true
    delete_retention_policy {
      days = 7
    }
  }
}

resource "azurerm_storage_container" "claims" {
  name                  = "claims"
  storage_account_id    = azurerm_storage_account.claims.id
  container_access_type = "private"
}

# Events that Event Grid could not deliver to the queue. They have their own account because Event
# Grid insists on write access to the whole account, and it must not be able to write claims.
resource "azurerm_storage_account" "undelivered" {
  name                            = "stdead${local.id}"
  resource_group_name             = azurerm_resource_group.lab.name
  location                        = azurerm_resource_group.lab.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  shared_access_key_enabled       = false
  allow_nested_items_to_be_public = false
  tags                            = local.tags
}

resource "azurerm_storage_container" "undelivered" {
  name                  = "undelivered-events"
  storage_account_id    = azurerm_storage_account.undelivered.id
  container_access_type = "private"
}

# Used by the Functions runtime: deployment package, timer locks and Durable Functions state.
resource "azurerm_storage_account" "host" {
  name                            = "sthost${local.id}"
  resource_group_name             = azurerm_resource_group.lab.name
  location                        = azurerm_resource_group.lab.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  shared_access_key_enabled       = false
  allow_nested_items_to_be_public = false
  tags                            = local.tags
}

resource "azurerm_storage_container" "package" {
  name                  = "function-package"
  storage_account_id    = azurerm_storage_account.host.id
  container_access_type = "private"
}

resource "azurerm_cosmosdb_account" "jobs" {
  name                         = "cosmos-${local.id}"
  resource_group_name          = azurerm_resource_group.lab.name
  location                     = azurerm_resource_group.lab.location
  offer_type                   = "Standard"
  local_authentication_enabled = false
  tags                         = local.tags

  capabilities {
    name = "EnableServerless"
  }
  consistency_policy {
    consistency_level = "Session"
  }
  geo_location {
    location          = azurerm_resource_group.lab.location
    failover_priority = 0
  }
}

resource "azurerm_cosmosdb_sql_database" "lab" {
  name                = "claimslab"
  resource_group_name = azurerm_resource_group.lab.name
  account_name        = azurerm_cosmosdb_account.jobs.name
}

resource "azurerm_cosmosdb_sql_container" "jobs" {
  name                = "jobs"
  resource_group_name = azurerm_resource_group.lab.name
  account_name        = azurerm_cosmosdb_account.jobs.name
  database_name       = azurerm_cosmosdb_sql_database.lab.name
  partition_key_paths = ["/job_id"]
}
