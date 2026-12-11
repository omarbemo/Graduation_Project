resource "azurerm_linux_function_app" "fn" {
  name = "${var.prefix}-func"
}
