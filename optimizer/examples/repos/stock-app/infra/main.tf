# Made-up infrastructure for the example stock-vm-11.

variable "admin_public_key" {
  type        = string
  description = "SSH public key of the administrator, given at deploy time"
}

variable "network_interface_id" {
  type = string
}

resource "azurerm_linux_virtual_machine" "stock" {
  name                  = "stock-vm-11"
  location              = "eastus"
  resource_group_name   = "prod-rg"
  size                  = "Standard_D2s_v5"
  admin_username        = "deploy"
  network_interface_ids = [var.network_interface_id]

  admin_ssh_key {
    username   = "deploy"
    public_key = var.admin_public_key
  }

  os_disk {
    caching              = "ReadWrite"
    storage_account_type = "Premium_LRS"
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = "server"
    version   = "latest"
  }
}
