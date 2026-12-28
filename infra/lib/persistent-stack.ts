import * as cdk from 'aws-cdk-lib';
import * as ecr from 'aws-cdk-lib/aws-ecr';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as route53 from 'aws-cdk-lib/aws-route53';
import * as s3 from 'aws-cdk-lib/aws-s3';

export class TreesPersistentStack extends cdk.Stack {
  public readonly hostedZone: route53.CfnHostedZone;
  public readonly ecrRepository: ecr.CfnRepository;
  public readonly gremlinEcrRepository: ecr.CfnRepository;
  public readonly graphSnapshotBucket: s3.CfnBucket;

  public constructor(scope: cdk.App, id: string, props: cdk.StackProps) {
    super(scope, id, props);

    this.hostedZone = new route53.CfnHostedZone(this, 'TreesLabZone', {
      name: 'trees-lab.com.',
      hostedZoneConfig: { comment: 'HostedZone created by Route53 Registrar' },
    });
    this.hostedZone.cfnOptions.deletionPolicy = cdk.CfnDeletionPolicy.RETAIN;

    this.ecrRepository = new ecr.CfnRepository(this, 'FlaskTreeApiEcr', {
      repositoryName: 'flask-tree-api',
      imageScanningConfiguration: { scanOnPush: true },
      encryptionConfiguration: { encryptionType: 'AES256' },
      imageTagMutability: 'MUTABLE',
    });
    this.ecrRepository.cfnOptions.deletionPolicy = cdk.CfnDeletionPolicy.RETAIN;

    this.gremlinEcrRepository = new ecr.CfnRepository(this, 'FlaskTreeGremlinEcr', {
      repositoryName: 'flask-tree-gremlin',
      imageScanningConfiguration: { scanOnPush: true },
      encryptionConfiguration: { encryptionType: 'AES256' },
      imageTagMutability: 'MUTABLE',
    });
    this.gremlinEcrRepository.cfnOptions.deletionPolicy = cdk.CfnDeletionPolicy.RETAIN;

    // The graph's only durable copy: one object per tree, written by the API after every
    // change. Old versions are kept for a week to undo bad edits.
    this.graphSnapshotBucket = new s3.CfnBucket(this, 'GraphSnapshotBucket', {
      bucketName: `trees-graph-snapshots-${this.account}`,
      versioningConfiguration: { status: 'Enabled' },
      lifecycleConfiguration: {
        rules: [{
          id: 'expire-old-versions',
          status: 'Enabled',
          noncurrentVersionExpiration: { noncurrentDays: 7 },
          expiredObjectDeleteMarker: true,
        }],
      },
      publicAccessBlockConfiguration: {
        blockPublicAcls: true,
        blockPublicPolicy: true,
        ignorePublicAcls: true,
        restrictPublicBuckets: true,
      },
      bucketEncryption: {
        serverSideEncryptionConfiguration: [{ serverSideEncryptionByDefault: { sseAlgorithm: 'AES256' } }],
      },
      ownershipControls: { rules: [{ objectOwnership: 'BucketOwnerEnforced' }] },
    });
    this.graphSnapshotBucket.cfnOptions.deletionPolicy = cdk.CfnDeletionPolicy.RETAIN;
    this.graphSnapshotBucket.cfnOptions.updateReplacePolicy = cdk.CfnDeletionPolicy.RETAIN;

    new s3.CfnBucketPolicy(this, 'GraphSnapshotBucketPolicy', {
      bucket: this.graphSnapshotBucket.ref,
      policyDocument: {
        Version: '2012-10-17',
        Statement: [{
          Sid: 'DenyInsecureTransport',
          Effect: 'Deny',
          Principal: '*',
          Action: 's3:*',
          Resource: [this.graphSnapshotBucket.attrArn, `${this.graphSnapshotBucket.attrArn}/*`],
          Condition: { Bool: { 'aws:SecureTransport': 'false' } },
        }],
      },
    });

    new iam.CfnRole(this, 'GithubActionsFlaskDeployRole', {
      roleName: 'github-actions-flask-trees-deploy',
      assumeRolePolicyDocument: {
        Version: '2012-10-17',
        Statement: [{
          Effect: 'Allow',
          Principal: { Federated: `arn:aws:iam::${this.account}:oidc-provider/token.actions.githubusercontent.com` },
          Action: 'sts:AssumeRoleWithWebIdentity',
          Condition: {
            // GitHub's immutable subject (owner@id/repo@id) survives repo renames and transfers.
            // Only main may deploy.
            StringEquals: {
              'token.actions.githubusercontent.com:aud': 'sts.amazonaws.com',
              'token.actions.githubusercontent.com:sub':
                'repo:hhillredondo@57966292/flask-tree-endpoints@749136612:ref:refs/heads/main',
            },
          },
        }],
      },
      policies: [{
        policyName: 'ecr-push-ecs-deploy',
        policyDocument: {
          Version: '2012-10-17',
          Statement: [
            {
              Sid: 'ECRPush',
              Effect: 'Allow',
              Action: [
                'ecr:GetAuthorizationToken', 'ecr:BatchCheckLayerAvailability', 'ecr:BatchGetImage',
                'ecr:CompleteLayerUpload', 'ecr:GetDownloadUrlForLayer', 'ecr:InitiateLayerUpload',
                'ecr:PutImage', 'ecr:UploadLayerPart',
              ],
              Resource: '*',
            },
            {
              Sid: 'ECSDeploy',
              Effect: 'Allow',
              Action: ['ecs:UpdateService', 'ecs:DescribeServices'],
              Resource: `arn:aws:ecs:${this.region}:${this.account}:service/trees-api-*/trees-api-svc-*`,
            },
          ],
        },
      }],
    });
  }
}
