from mypy_boto3_ec2.client import EC2Client
from mypy_boto3_ec2.type_defs import SubnetTypeDef


def describe_subnets(ec2_client: EC2Client, vpc_id: str, subnet_ids: list[str]) -> list[SubnetTypeDef]:
    """Describe the given subnets of one VPC; an empty list asks for nothing rather than for every subnet.

    The VPC filter scopes the call to the deployment's own network: a subnet id from another VPC is
    simply not returned.
    """
    if not subnet_ids:
        return []
    paginator = ec2_client.get_paginator("describe_subnets")
    subnets: list[SubnetTypeDef] = []
    for page in paginator.paginate(SubnetIds=subnet_ids, Filters=[{"Name": "vpc-id", "Values": [vpc_id]}]):
        subnets.extend(page.get("Subnets", []))
    return subnets
