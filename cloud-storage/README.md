# Cloud-Based File Storage System
Flask + HTML/CSS/JS, files in AWS S3 (IAM role access), hosted on EC2, monitored with CloudWatch.
User accounts and file details are kept in SQLite (`instance/app.db`).

## Run locally (no AWS needed)
    python -m venv venv
    source venv/bin/activate        # Windows: venv\Scripts\activate
    pip install -r requirements.txt
    python app.py                   # http://127.0.0.1:5000
With `S3_BUCKET` empty, files are saved in `instance/uploads`.

## Deploy to AWS (region ap-south-1)
1. **S3:** create a bucket and keep "Block all public access" on.
2. **IAM:** create a role for EC2. Add `deploy/iam-policy.json` (put in your bucket name) and the managed policy `CloudWatchAgentServerPolicy`.
3. **EC2:** launch Ubuntu 24.04 with that role. Allow port 80 from anywhere and port 22 from your IP only.
4. Copy the zip up, then on the server:

        sudo apt update && sudo apt install -y python3-venv nginx unzip
        unzip cloud-storage.zip && cd cloud-storage
        python3 -m venv venv && venv/bin/pip install -r requirements.txt
        cp .env.example .env && nano .env    # set SECRET_KEY and S3_BUCKET
        sudo cp deploy/cloudstorage.service /etc/systemd/system/
        sudo systemctl enable --now cloudstorage
        sudo cp deploy/nginx.conf /etc/nginx/sites-available/default
        sudo systemctl restart nginx

5. **CloudWatch:**

        wget https://amazoncloudwatch-agent.s3.amazonaws.com/ubuntu/amd64/latest/amazon-cloudwatch-agent.deb
        sudo dpkg -i amazon-cloudwatch-agent.deb
        sudo /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -s -c file:$PWD/deploy/cloudwatch-agent.json

   In the console, add alarms on EC2 `CPUUtilization` > 80% and `StatusCheckFailed` >= 1.

## Notes
- HTTP is for demos only. For real use add a domain and TLS (certbot), then set `HTTPS=1`.
- Share links work for anyone who has them; the email is only a label and no mail is sent.
- Not included: Google sign-in, forgot password, profile photo.
