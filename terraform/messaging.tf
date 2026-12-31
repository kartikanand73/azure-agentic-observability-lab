resource "azurerm_servicebus_namespace" "lab" {
  name                = "sb-${local.id}"
  resource_group_name = azurerm_resource_group.lab.name
  location            = azurerm_resource_group.lab.location
  sku                 = "Standard" # Basic has no duplicate detection
  local_auth_enabled  = false
  minimum_tls_version = "1.2"
  tags                = local.tags
}

resource "azurerm_servicebus_queue" "ingestion" {
  name               = "claim-uploads"
  namespace_id       = azurerm_servicebus_namespace.lab.id
  max_delivery_count = 5
  lock_duration      = "PT5M"
}

# Only scheduled mode uses this queue. It stays in both modes, so a switch never deletes messages.
resource "azurerm_servicebus_queue" "processing" {
  name                                    = "claim-jobs"
  namespace_id                            = azurerm_servicebus_namespace.lab.id
  max_delivery_count                      = 5
  lock_duration                           = "PT5M"
  requires_duplicate_detection            = true
  duplicate_detection_history_time_window = "PT10M"
}

resource "azurerm_eventgrid_system_topic" "uploads" {
  name                = "evgt-${local.id}"
  resource_group_name = azurerm_resource_group.lab.name
  location            = azurerm_resource_group.lab.location
  source_resource_id  = azurerm_storage_account.claims.id
  topic_type          = "Microsoft.Storage.StorageAccounts"
  tags                = local.tags
  identity {
    type = "SystemAssigned"
  }
}

resource "azurerm_eventgrid_system_topic_event_subscription" "uploads" {
  name                  = "claim-uploads"
  system_topic          = azurerm_eventgrid_system_topic.uploads.name
  resource_group_name   = azurerm_resource_group.lab.name
  event_delivery_schema = "EventGridSchema"
  included_event_types  = ["Microsoft.Storage.BlobCreated"]
  service_bus_queue_id  = azurerm_servicebus_queue.ingestion.id

  subject_filter {
    subject_begins_with = "/blobServices/default/containers/${azurerm_storage_container.claims.name}/blobs/incoming/"
    subject_ends_with   = ".json"
  }
  delivery_identity {
    type = "SystemAssigned"
  }
  dead_letter_identity {
    type = "SystemAssigned"
  }
  storage_blob_dead_letter_destination {
    storage_account_id          = azurerm_storage_account.undelivered.id
    storage_blob_container_name = azurerm_storage_container.undelivered.name
  }
  retry_policy {
    max_delivery_attempts = 10
    event_time_to_live    = 60
  }
  depends_on = [time_sleep.roles]
}
