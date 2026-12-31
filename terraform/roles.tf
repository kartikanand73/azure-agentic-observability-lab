# Who may do what. Every role is limited to one resource, or to one container or queue inside it.
locals {
  app = azurerm_user_assigned_identity.app.principal_id

  app_roles = {
    host_blobs       = [azurerm_storage_account.host.id, "Storage Blob Data Owner"]
    host_queues      = [azurerm_storage_account.host.id, "Storage Queue Data Contributor"]
    host_tables      = [azurerm_storage_account.host.id, "Storage Table Data Contributor"]
    read_claims      = [azurerm_storage_container.claims.id, "Storage Blob Data Reader"]
    receive_uploads  = [azurerm_servicebus_queue.ingestion.id, "Azure Service Bus Data Receiver"]
    receive_jobs     = [azurerm_servicebus_queue.processing.id, "Azure Service Bus Data Receiver"]
    send_jobs        = [azurerm_servicebus_queue.processing.id, "Azure Service Bus Data Sender"]
    call_agent       = [azurerm_cognitive_account_project.claims.id, "Foundry Agent Consumer"]
  }
  event_grid_roles = {
    deliver     = [azurerm_servicebus_queue.ingestion.id, "Azure Service Bus Data Sender"]
    undelivered = [azurerm_storage_account.undelivered.id, "Storage Blob Data Contributor"]
  }
  operator_roles = var.operator_access ? {
    package     = [azurerm_storage_account.host.id, "Storage Blob Data Contributor"]
    claims      = [azurerm_storage_account.claims.id, "Storage Blob Data Contributor"]
    queues_read = [azurerm_servicebus_namespace.lab.id, "Azure Service Bus Data Receiver"]
    queues_send = [azurerm_servicebus_namespace.lab.id, "Azure Service Bus Data Sender"]
    agents      = [azurerm_cognitive_account_project.claims.id, "Foundry Project Manager"]
  } : {}
}

resource "azurerm_role_assignment" "app" {
  for_each             = local.app_roles
  scope                = each.value[0]
  role_definition_name = each.value[1]
  principal_id         = local.app
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "event_grid" {
  for_each             = local.event_grid_roles
  scope                = each.value[0]
  role_definition_name = each.value[1]
  principal_id         = azurerm_eventgrid_system_topic.uploads.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "operator" {
  for_each             = local.operator_roles
  scope                = each.value[0]
  role_definition_name = each.value[1]
  principal_id         = data.azurerm_client_config.current.object_id
}

# Cosmos DB has its own role system. This is its built-in Data Contributor role.
resource "azurerm_cosmosdb_sql_role_assignment" "jobs" {
  for_each = merge(
    { app = local.app },
    var.operator_access ? { operator = data.azurerm_client_config.current.object_id } : {},
  )
  resource_group_name = azurerm_resource_group.lab.name
  account_name        = azurerm_cosmosdb_account.jobs.name
  role_definition_id  = "${azurerm_cosmosdb_account.jobs.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002"
  principal_id        = each.value
  scope               = "${azurerm_cosmosdb_account.jobs.id}/dbs/${azurerm_cosmosdb_sql_database.lab.name}/colls/${azurerm_cosmosdb_sql_container.jobs.name}"
}

# New roles take a while to work everywhere in Azure.
resource "time_sleep" "roles" {
  triggers        = { event_grid = azurerm_role_assignment.event_grid["undelivered"].id }
  create_duration = "90s"
  depends_on = [
    azurerm_role_assignment.app,
    azurerm_role_assignment.event_grid,
    azurerm_cosmosdb_sql_role_assignment.jobs,
  ]
}
