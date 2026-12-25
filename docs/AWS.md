# Run Phoenix on AWS (nothing is installed on your computer)

Everything is done in the AWS website. Costs about US$40 a month for a `t3.medium` with a 30 GB disk and
a fixed IP address in Mumbai, plus Claude usage. Check current prices in AWS.

## 1. Start the server
Set the region (top right) to **Asia Pacific (Mumbai)**, then **EC2 → Launch instance**.

| Field | Choose |
|---|---|
| Name | phoenix |
| Image | Ubuntu Server 24.04 LTS (64-bit x86) |
| Instance type | t3.medium |
| Key pair | Proceed without a key pair |
| Storage | 30 GiB gp3, and turn **Encrypted** on (Advanced) |

Network settings → **Edit** → create a security group with only these two rules:

| Type | Source |
|---|---|
| HTTPS | **My IP** |
| SSH | Custom → `com.amazonaws.ap-south-1.ec2-instance-connect` |

Never choose "Anywhere". Under **Advanced details → User data**, paste all of
[`deploy/aws/user-data.sh`](../deploy/aws/user-data.sh). Launch, and wait about 10 minutes.

## 2. Give it a fixed address
**EC2 → Elastic IPs → Allocate**, then **Actions → Associate** with `phoenix`.

## 3. Finish in the browser terminal
Select the instance → **Connect → EC2 Instance Connect → Connect**. Run one line at a time:

    sudo bash /opt/phoenix/deploy/aws/install.sh
    sudo bash /opt/phoenix/deploy/aws/add-user.sh YOURNAME
    sudo bash /opt/phoenix/deploy/aws/claude.sh

The first line prints your address. `claude.sh` asks for the API key from console.anthropic.com.
Set a spend limit there.

## 4. Open it
Go to the printed `https://` address. The browser warns about the certificate, because the server signs its
own. Choose Advanced and continue **for testing only**. Before real evidence, use a domain name with a
trusted certificate.

## Later
- Update: `sudo bash /opt/phoenix/deploy/aws/update.sh`
- Page stops opening: your internet address changed. Edit the HTTPS rule and choose **My IP** again.
- The install log, if it fails: `sudo tail -40 /var/log/cloud-init-output.log`
- Back up with an EBS snapshot. Terminating the instance deletes the data.
