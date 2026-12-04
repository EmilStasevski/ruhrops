output "catalog" { value = databricks_catalog.main.name }
output "raw_volume_path" { value = "/Volumes/${databricks_catalog.main.name}/${databricks_schema.smard.name}/${databricks_volume.raw.name}" }
output "ci_application_id" { value = local.ci_appid }
