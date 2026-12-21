import unittest
from unittest.mock import Mock

from botocore.exceptions import ClientError

from jupyter_deploy.api.aws.ec2.ec2_subnet import describe_subnets


class TestDescribeSubnets(unittest.TestCase):
    def test_describes_each_subnet(self) -> None:
        client = Mock()
        client.get_paginator.return_value.paginate.return_value = [
            {"Subnets": [{"SubnetId": "subnet-1", "AvailabilityZone": "us-west-2a"}]},
            {"Subnets": [{"SubnetId": "subnet-2", "AvailabilityZone": "us-west-2b"}]},
        ]

        result = describe_subnets(client, "vpc-1", ["subnet-1", "subnet-2"])

        client.get_paginator.assert_called_once_with("describe_subnets")
        client.get_paginator.return_value.paginate.assert_called_once_with(
            SubnetIds=["subnet-1", "subnet-2"], Filters=[{"Name": "vpc-id", "Values": ["vpc-1"]}]
        )
        self.assertEqual([s["SubnetId"] for s in result], ["subnet-1", "subnet-2"])

    def test_no_subnet_makes_no_call(self) -> None:
        client = Mock()

        self.assertEqual(describe_subnets(client, "vpc-1", []), [])
        client.get_paginator.assert_not_called()

    def test_errors_raise(self) -> None:
        client = Mock()
        client.get_paginator.return_value.paginate.side_effect = ClientError(
            {"Error": {"Code": "InvalidSubnetID.NotFound", "Message": "missing"}}, "DescribeSubnets"
        )

        with self.assertRaises(ClientError):
            describe_subnets(client, "vpc-1", ["subnet-1"])
