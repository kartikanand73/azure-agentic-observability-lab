output "lab" {
  description = "Everything the scripts need. No secrets."
  value = {
    resource_group     = azurerm_resource_group.lab.name
    location           = azurerm_resource_group.lab.location
    workflow_mode      = var.workflow_mode
    schedule_minutes   = var.schedule_minutes
    fault_injection    = var.fault_injection
    function_app       = azurerm_function_app_flex_consumption.app.name
    claims_account_url = trimsuffix(azurerm_storage_account.claims.primary_blob_endpoint, "/")
    claims_container   = azurerm_storage_container.claims.name
    claims_scope       = azurerm_storage_container.claims.id
    servicebus         = "${azurerm_servicebus_namespace.lab.name}.servicebus.windows.net"
    ingestion_queue    = azurerm_servicebus_queue.ingestion.name
    processing_queue   = azurerm_servicebus_queue.processing.name
    cosmos_endpoint    = azurerm_cosmosdb_account.jobs.endpoint
    cosmos_database    = azurerm_cosmosdb_sql_database.lab.name
    workspace_id       = azurerm_log_analytics_workspace.lab.workspace_id
    foundry_account    = azurerm_cognitive_account.foundry.name
    foundry_scope      = azurerm_cognitive_account.foundry.id
    project_scope      = azurerm_cognitive_account_project.claims.id
    project_endpoint   = local.project_endpoint
    model_deployment   = azurerm_cognitive_deployment.model.name
    agent_name         = var.agent_name
    review_limit       = var.review_limit
    workbook_id        = azurerm_application_insights_workbook.lab.id
  }
}

output "telemetry_connection" {
  description = "Lets operator scripts write their replay events next to everything else."
  value       = azurerm_application_insights.lab.connection_string
  sensitive   = true
}
