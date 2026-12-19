import aws_cdk as cdk

from warmlink_infra.stack import WarmLinkStack

app = cdk.App()
env_name = app.node.try_get_context("env") or "dev"  # dev for building, demo is frozen at the demo freeze (plan §4)
WarmLinkStack(app, f"WarmLink-{env_name}", env_name=env_name, env=cdk.Environment(region="ap-south-1"))
app.synth()
