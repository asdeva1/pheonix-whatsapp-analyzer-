# Run Phoenix on Azure (nothing is installed on your computer)

Everything is done in the Azure website. About US$25 a month for a `Standard_B2als_v2` (2 vCPU, 4 GB) in
Central India with disk and fixed IP, plus Claude usage. Check current prices in Azure.

## 1. Create the server
**Quick way:** open [this ready-made form](https://portal.azure.com/#create/Microsoft.Template/uri/https%3A%2F%2Fraw.githubusercontent.com%2Fasdeva1%2Fpheonix-whatsapp-analyzer-%2Fmain%2Fdeploy%2Fazure%2Ftemplate.json), choose a
resource group and Central India, type your public IP and a password, then **Review + create**. Or by hand:

**Virtual machines → Create → Azure virtual machine**.

| Field | Choose |
|---|---|
| Resource group | New: `phoenix` |
| Name | phoenix |
| Region | Central India |
| Image | Ubuntu Server 24.04 LTS (x64) |
| Size | Standard_B2als_v2 |
| Authentication | Password, user name `phoenixadmin` (you type the password) |
| Public inbound ports | None |
| OS disk | 30 GiB or more, Standard SSD (Azure encrypts it) |
| Public IP | New, Standard, static |

On **Networking**, set the network security group to **Advanced** and add only these two inbound rules:

| Port | Source |
|---|---|
| 443 | **My IP address** |
| 22 | IP address `168.63.129.16` (the portal's own browser terminal) |

Never choose "Any". On **Advanced → Custom data**, paste all of
[`deploy/aws/user-data.sh`](../deploy/aws/user-data.sh) (it works on Azure too). Create, and wait about 10 minutes.

## 2. Finish in the browser terminal
Open the VM → **Connect → Bastion** (the free Developer option) → sign in as `phoenixadmin`.
Run one line at a time:

    sudo bash /opt/phoenix/deploy/aws/install.sh
    sudo bash /opt/phoenix/deploy/aws/add-user.sh YOURNAME
    sudo bash /opt/phoenix/deploy/aws/claude.sh

The first line prints your address. `claude.sh` asks for the API key from console.anthropic.com.
Set a spend limit there.

## 3. Open it
Go to the printed `https://` address. The browser warns about the certificate, because the server signs its
own. Choose Advanced and continue **for testing only**. Before real evidence, use a domain name with a
trusted certificate.

## Later
- Update: `sudo bash /opt/phoenix/deploy/aws/update.sh`
- Page stops opening: your internet address changed. Edit the port 443 rule.
- The install log, if it fails: `sudo tail -40 /var/log/cloud-init-output.log`
- Back up with a disk snapshot. Deleting the VM or resource group deletes the data.
