#!/usr/bin/env bash
# Movie Magic - AWS resource and IAM provisioning
# Run from an authenticated AWS CLI session. No credentials are stored in this script.
set -euo pipefail

AWS_PROFILE="${AWS_PROFILE:-movie-magic-new}"
export AWS_PROFILE
AWS_REGION="${AWS_REGION:-ap-south-1}"
SNS_TOPIC_NAME="${SNS_TOPIC_NAME:-MovieMagic-Notifications}"
ADMIN_ALERT_EMAIL="${ADMIN_ALERT_EMAIL:-}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
POLICY_TMP="$(mktemp)"
trap 'rm -f "${POLICY_TMP}"' EXIT

ACCOUNT_ID="$(aws sts get-caller-identity --region "${AWS_REGION}" --query Account --output text)"
echo "==> Using AWS profile ${AWS_PROFILE}, account ${ACCOUNT_ID}, region ${AWS_REGION}"

ensure_role() {
  local role_name="$1"
  local trust_policy="$2"
  if aws iam get-role --role-name "${role_name}" >/dev/null 2>&1; then
    echo "  Role ${role_name} already exists."
  else
    aws iam create-role \
      --role-name "${role_name}" \
      --assume-role-policy-document "$(cat "${trust_policy}")" >/dev/null
    aws iam wait role-exists --role-name "${role_name}"
    echo "  Created role ${role_name}."
  fi
}

ensure_role "aws-elasticbeanstalk-service-role" "${SCRIPT_DIR}/eb_service_trust_policy.json"
aws iam attach-role-policy \
  --role-name "aws-elasticbeanstalk-service-role" \
  --policy-arn "arn:aws:iam::aws:policy/service-role/AWSElasticBeanstalkService"

ensure_role "aws-elasticbeanstalk-ec2-role" "${SCRIPT_DIR}/eb_instance_trust_policy.json"
aws iam attach-role-policy \
  --role-name "aws-elasticbeanstalk-ec2-role" \
  --policy-arn "arn:aws:iam::aws:policy/AWSElasticBeanstalkWebTier"
aws iam attach-role-policy \
  --role-name "aws-elasticbeanstalk-ec2-role" \
  --policy-arn "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"

sed "s/<ACCOUNT_ID>/${ACCOUNT_ID}/g" "${SCRIPT_DIR}/iam_policy.json" > "${POLICY_TMP}"
POLICY_NAME="MovieMagic-InstancePolicy"
POLICY_ARN="$(aws iam list-policies --scope Local --query "Policies[?PolicyName=='${POLICY_NAME}'].Arn | [0]" --output text)"
if [[ "${POLICY_ARN}" == "None" || -z "${POLICY_ARN}" ]]; then
  POLICY_ARN="$(aws iam create-policy \
    --policy-name "${POLICY_NAME}" \
    --policy-document "$(cat "${POLICY_TMP}")" \
    --query Policy.Arn --output text)"
else
  VERSION_COUNT="$(aws iam list-policy-versions \
    --policy-arn "${POLICY_ARN}" \
    --query 'length(Versions)' --output text)"
  if [[ "${VERSION_COUNT}" -ge 5 ]]; then
    OLDEST_VERSION="$(aws iam list-policy-versions \
      --policy-arn "${POLICY_ARN}" \
      --query 'sort_by(Versions[?IsDefaultVersion==`false`], &CreateDate)[0].VersionId' \
      --output text)"
    aws iam delete-policy-version \
      --policy-arn "${POLICY_ARN}" \
      --version-id "${OLDEST_VERSION}"
  fi
  aws iam create-policy-version \
    --policy-arn "${POLICY_ARN}" \
    --policy-document "$(cat "${POLICY_TMP}")" \
    --set-as-default >/dev/null
fi
aws iam attach-role-policy \
  --role-name "aws-elasticbeanstalk-ec2-role" \
  --policy-arn "${POLICY_ARN}"

if aws iam get-instance-profile --instance-profile-name "aws-elasticbeanstalk-ec2-role" >/dev/null 2>&1; then
  echo "  Instance profile aws-elasticbeanstalk-ec2-role already exists."
else
  aws iam create-instance-profile \
    --instance-profile-name "aws-elasticbeanstalk-ec2-role" >/dev/null
fi
if ! aws iam list-instance-profiles-for-role \
  --role-name "aws-elasticbeanstalk-ec2-role" \
  --query "InstanceProfiles[?InstanceProfileName=='aws-elasticbeanstalk-ec2-role']" \
  --output text | grep -q "aws-elasticbeanstalk-ec2-role"; then
  aws iam add-role-to-instance-profile \
    --instance-profile-name "aws-elasticbeanstalk-ec2-role" \
    --role-name "aws-elasticbeanstalk-ec2-role"
fi

echo "==> Provisioning Movie Magic DynamoDB tables in region: ${AWS_REGION}"

create_table() {
  local table_name="$1"
  local pk_name="$2"
  echo "Creating table ${table_name} (PK: ${pk_name})..."
  if aws dynamodb describe-table --table-name "${table_name}" --region "${AWS_REGION}" >/dev/null 2>&1; then
    echo "  Table ${table_name} already exists, skipping."
  else
    aws dynamodb create-table \
      --table-name "${table_name}" \
      --attribute-definitions "AttributeName=${pk_name},AttributeType=S" \
      --key-schema "AttributeName=${pk_name},KeyType=HASH" \
      --billing-mode PAY_PER_REQUEST \
      --region "${AWS_REGION}" \
      --tags Key=Project,Value=MovieMagic Key=ManagedBy,Value=AWSCLI >/dev/null
    aws dynamodb wait table-exists --table-name "${table_name}" --region "${AWS_REGION}"
    echo "  Created ${table_name}."
  fi
}

create_table "MovieMagic_Users" "email"
create_table "MovieMagic_Movies" "movie_id"
create_table "MovieMagic_Theatres" "theatre_id"
create_table "MovieMagic_Shows" "show_id"
create_table "MovieMagic_Bookings" "booking_id"
create_table "MovieMagic_Notifications" "notification_id"

echo "==> Creating/Fetching SNS Topic: ${SNS_TOPIC_NAME}"
TOPIC_ARN=$(aws sns create-topic --name "${SNS_TOPIC_NAME}" --region "${AWS_REGION}" --query 'TopicArn' --output text)
echo "SNS_TOPIC_ARN=${TOPIC_ARN}"

if [[ -n "${ADMIN_ALERT_EMAIL}" ]]; then
  echo "==> Subscribing ${ADMIN_ALERT_EMAIL} to ${TOPIC_ARN} (confirm via email inbox)"
  aws sns subscribe \
    --topic-arn "${TOPIC_ARN}" \
    --protocol email \
    --notification-endpoint "${ADMIN_ALERT_EMAIL}" \
    --region "${AWS_REGION}" >/dev/null
fi

echo "==> Done! Export these non-secret environment variables on your EC2 instance:"
echo "export APP_MODE=aws"
echo "export AWS_REGION=${AWS_REGION}"
echo "export SNS_TOPIC_ARN=${TOPIC_ARN}"
