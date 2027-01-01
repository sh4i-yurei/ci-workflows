// Renovate's settings for one job: keep a caller's pins of these shared workflows at main's newest commit.
// Renovate never merges here. shared-update.yml sets REPOSITORY and SENTENCE.
module.exports = {
  platform: 'github',
  repositories: [process.env.REPOSITORY],
  onboarding: false,
  requireConfig: 'ignored',
  dependencyDashboard: { enabled: false },
  automerge: false,
  platformAutomerge: false,
  suppressNotifications: ['prIgnoreNotification'],
  semanticCommits: 'disabled',
  // One slash only, and a prefix nobody else uses: Renovate treats every branch under it as its own.
  branchPrefix: 'agent/shared-ci-checks-',
  prHourlyLimit: 0,
  prConcurrentLimit: 0,
  rebaseWhen: 'conflicted',
  enabledManagers: ['custom.regex'],
  customManagers: [
    {
      customType: 'regex',
      managerFilePatterns: ['/^\\.github/workflows/ci\\.yml$/'],
      matchStrings: [
        'uses: sh4i-yurei/ci-workflows/\\.github/workflows/[a-z-]+\\.yml@(?<currentDigest>[0-9a-f]{40})',
      ],
      currentValueTemplate: 'main',
      depNameTemplate: 'sh4i-yurei/ci-workflows',
      packageNameTemplate: 'https://github.com/sh4i-yurei/ci-workflows',
      datasourceTemplate: 'git-refs',
    },
  ],
  packageRules: [
    {
      matchDepNames: ['sh4i-yurei/ci-workflows'],
      branchTopic: '{{newDigest}}',
      commitMessageAction: 'Use',
      commitMessageTopic: 'the latest shared CI checks',
      commitMessageExtra: '',
      commitMessageSuffix: '',
      recreateWhen: 'never',
      prHeader: process.env.SENTENCE,
      prBodyTemplate: '{{{header}}}\n\n{{{table}}}',
    },
  ],
};
