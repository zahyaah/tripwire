import {Banner} from '@astryxdesign/core/Banner';
import {Heading} from '@astryxdesign/core/Heading';
import {HStack} from '@astryxdesign/core/HStack';
import {Layout, LayoutContent} from '@astryxdesign/core/Layout';
import {Link} from '@astryxdesign/core/Link';
import {MetadataList, MetadataListItem} from '@astryxdesign/core/MetadataList';
import {StatusDot} from '@astryxdesign/core/StatusDot';
import {Table} from '@astryxdesign/core/Table';
import type {TableColumn} from '@astryxdesign/core/Table';
import {Text} from '@astryxdesign/core/Text';
import {VStack} from '@astryxdesign/core/VStack';

import {count, plural, score, seconds} from './format';
import type {ConfigSection, IndexData, SummaryRow, TaskRow} from './types';

const KS = ['1', '2', '3', '4'] as const;
const BASELINE = 'baseline';

function passKColumn(k: (typeof KS)[number]): TableColumn<SummaryRow> {
  return {
    key: `pass_${k}`,
    header: `pass^${k}`,
    align: 'end',
    renderCell: row => {
      const covered = row.pass_k_tasks[k] ?? 0;
      return (
        <VStack gap={0} hAlign="end">
          <Text hasTabularNumbers weight="medium">
            {score(row.pass_k[k])}
          </Text>
          {/* A pass^k over fewer tasks than the row is a different number; say so. */}
          {row.pass_k[k] !== null && covered < row.tasks ? (
            <Text type="supporting" color="secondary" hasTabularNumbers>
              {covered} of {row.tasks} tasks
            </Text>
          ) : null}
        </VStack>
      );
    },
  };
}

function summaryColumns(hasGates: boolean): TableColumn<SummaryRow>[] {
  const columns: TableColumn<SummaryRow>[] = [
    {
      key: 'config',
      header: 'Config',
      renderCell: row => (
        <VStack gap={0}>
          <Text weight="semibold">{row.config}</Text>
          <Text type="code" color="secondary">
            {row.agent_model}
          </Text>
        </VStack>
      ),
    },
    {
      key: 'episodes',
      header: 'Tasks × trials',
      align: 'end',
      renderCell: row => (
        <VStack gap={0} hAlign="end">
          <Text hasTabularNumbers>{plural(row.tasks, 'task')}</Text>
          <Text type="supporting" color="secondary" hasTabularNumbers>
            {plural(row.episodes, 'episode')}
          </Text>
        </VStack>
      ),
    },
    ...KS.map(passKColumn),
    {
      key: 'tokens',
      header: 'Agent tokens / task',
      align: 'end',
      renderCell: row => (
        <Text hasTabularNumbers>{count(row.mean_agent_tokens_per_task)}</Text>
      ),
    },
    {
      key: 'latency',
      header: 'p95 agent call',
      align: 'end',
      renderCell: row => (
        <Text hasTabularNumbers>{seconds(row.p95_agent_call_latency_ms)}</Text>
      ),
    },
  ];
  if (hasGates) {
    columns.push({
      key: 'gate',
      header: 'Gate vs baseline',
      renderCell: row =>
        row.gate === null ? (
          <Text color="secondary">—</Text>
        ) : (
          <VStack gap={0.5}>
            <HStack gap={1.5} vAlign="center">
              <StatusDot
                variant={row.gate.passed ? 'success' : 'error'}
                label={row.gate.passed ? 'Gate passed' : 'Gate failed'}
              />
              <Text weight="medium">{row.gate.passed ? 'Pass' : 'Fail'}</Text>
            </HStack>
            {row.gate.violations.map(v => (
              <Text key={v.check} type="supporting" color="secondary">
                {v.check} {v.delta}
              </Text>
            ))}
          </VStack>
        ),
    });
  }
  return columns;
}

const taskColumns: TableColumn<TaskRow>[] = [
  {
    key: 'task',
    header: 'Task',
    renderCell: row => (
      <Text type="code">
        {row.domain}/{row.task_id}
      </Text>
    ),
  },
  {
    key: 'passed',
    header: 'Passed',
    align: 'end',
    renderCell: row => (
      <Text hasTabularNumbers>
        {row.trials.filter(t => t.succeeded).length} / {row.trials.length}
      </Text>
    ),
  },
  {
    key: 'trials',
    header: 'Trials: open one to replay it',
    renderCell: row => (
      <HStack gap={3} wrap="wrap" vAlign="center">
        {row.trials.map(t => (
          <Link
            key={t.trial}
            href={t.href}
            label={`Trial ${String(t.trial)}: ${t.succeeded ? 'passed' : 'failed'}`}>
            <HStack gap={1} vAlign="center">
              <StatusDot
                variant={t.succeeded ? 'success' : 'error'}
                label={t.succeeded ? 'passed' : 'failed'}
              />
              <Text hasTabularNumbers>Trial {t.trial}</Text>
            </HStack>
          </Link>
        ))}
      </HStack>
    ),
  },
];

function EpisodeGrid({section}: {section: ConfigSection}) {
  return (
    <VStack gap={3}>
      <Heading level={2}>{section.config}: every episode</Heading>
      <Table
        data={section.tasks}
        columns={taskColumns}
        idKey={row => `${row.domain}/${row.task_id}`}
        density="compact"
        hasHover
      />
    </VStack>
  );
}

function Headline({row}: {row: SummaryRow}) {
  return (
    <MetadataList columns="multi" orientation="vertical" label={{position: 'top'}}>
      <MetadataListItem label="Baseline pass^1">
        <Text size="2xl" weight="semibold" hasTabularNumbers>
          {score(row.pass_k['1'])}
        </Text>
      </MetadataListItem>
      <MetadataListItem label="Baseline pass^4">
        <Text size="2xl" weight="semibold" hasTabularNumbers>
          {score(row.pass_k['4'])}
        </Text>
      </MetadataListItem>
      <MetadataListItem label="Episodes">
        <Text size="2xl" weight="semibold" hasTabularNumbers>
          {count(row.episodes)}
        </Text>
      </MetadataListItem>
      <MetadataListItem label="Spend">
        <Text size="2xl" weight="semibold" hasTabularNumbers>
          $0
        </Text>
      </MetadataListItem>
    </MetadataList>
  );
}

export function IndexPage({data}: {data: IndexData}) {
  const baseline = data.groups.find(g => g.config === BASELINE);
  return (
    <Layout
      height="auto"
      contentWidth={1080}
      content={
        <LayoutContent role="main" padding={0}>
          <VStack padding={6} gap={8}>
            <VStack gap={6}>
              <VStack gap={2}>
                <Heading level={1}>TripWire on τ²-bench</Heading>
                <Text color="secondary">
                  Retail and airline tasks, each run several times, built from recorded
                  episodes by <Text type="code">tripwire tau site</Text>.
                </Text>
              </VStack>
              {baseline !== undefined ? <Headline row={baseline} /> : null}
              <Banner
                status="info"
                collapsible={false}
                title="How to read these numbers"
                description="pass^k is the chance that k independent tries of the same task all succeed: pass^1 is the success rate, pass^4 is reliability. τ²-bench's own reward decides success. The simulated customer runs on a small local model, so these numbers are not comparable to the τ²-bench leaderboard. Every model call used a free tier or a local model."
              />
            </VStack>

            <VStack gap={3}>
              <Heading level={2}>Summary</Heading>
              <Table
                data={data.groups}
                columns={summaryColumns(data.groups.some(g => g.gate !== null))}
                idKey={row => `${row.config}/${row.agent_model}`}
                verticalAlign="top"
              />
            </VStack>

            {data.sections.map(section => (
              <EpisodeGrid key={section.config} section={section} />
            ))}
          </VStack>
        </LayoutContent>
      }
    />
  );
}
