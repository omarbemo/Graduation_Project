# Made-up infrastructure for the example web-vm-01.

variable "admin_public_key" {
  type        = string
  description = "SSH public key of the administrator, given at deploy time"
}

variable "subnet_id" {
  type = string
}

resource "azurerm_network_interface" "web" {
  name                = "web-nic"
  location            = "eastus"
  resource_group_name = "prod-rg"

  ip_configuration {
    name                          = "internal"
    subnet_id                     = var.subnet_id
    private_ip_address_allocation = "Dynamic"
  }
}

resource "azurerm_linux_virtual_machine" "web" {
  name                  = "web-vm-01"
  location              = "eastus"
  resource_group_name   = "prod-rg"
  size                  = "Standard_D4s_v5"
  admin_username        = "deploy"
  network_interface_ids = [azurerm_network_interface.web.id]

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
