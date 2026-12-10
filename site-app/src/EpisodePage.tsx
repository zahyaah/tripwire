import {Banner} from '@astryxdesign/core/Banner';
import {ChatMessage, ChatMessageBubble, ChatToolCalls} from '@astryxdesign/core/Chat';
import type {ChatToolCallItem} from '@astryxdesign/core/Chat';
import {CodeBlock} from '@astryxdesign/core/CodeBlock';
import {Heading} from '@astryxdesign/core/Heading';
import {HStack} from '@astryxdesign/core/HStack';
import {Item} from '@astryxdesign/core/Item';
import {Layout, LayoutContent} from '@astryxdesign/core/Layout';
import {Link} from '@astryxdesign/core/Link';
import {List} from '@astryxdesign/core/List';
import {MetadataList, MetadataListItem} from '@astryxdesign/core/MetadataList';
import {StatusDot} from '@astryxdesign/core/StatusDot';
import {Text} from '@astryxdesign/core/Text';
import {VStack} from '@astryxdesign/core/VStack';

import type {EpisodeData, MessageTurn, ToolTurn, Turn} from './types';

// Consecutive tool calls are one agent step: they render as one collapsible group.
type Block = {kind: 'message'; turn: MessageTurn; index: number} | {kind: 'tools'; turns: ToolTurn[]; index: number};

function toBlocks(turns: Turn[]): Block[] {
  const blocks: Block[] = [];
  turns.forEach((turn, index) => {
    const last = blocks.at(-1);
    if (turn.kind !== 'tool') {
      blocks.push({kind: 'message', turn, index});
    } else if (last?.kind === 'tools') {
      last.turns.push(turn);
    } else {
      blocks.push({kind: 'tools', turns: [turn], index});
    }
  });
  return blocks;
}

function Paragraphs({text}: {text: string}) {
  const lines = text.split('\n').filter(line => line.trim() !== '');
  return (
    <VStack gap={2}>
      {lines.map((line, i) => (
        <Text key={i} as="p" display="block">
          {line}
        </Text>
      ))}
    </VStack>
  );
}

function toolCall(turn: ToolTurn, index: number): ChatToolCallItem {
  return {
    key: String(index),
    name: turn.tool_name,
    target: turn.arguments,
    status: turn.error ? 'error' : 'complete',
    ...(turn.error ? {errorMessage: 'The tool returned an error'} : {}),
    resultDetail: (
      <VStack gap={2}>
        <CodeBlock code={turn.arguments} language="json" title="Arguments" width="100%" isWrapped />
        <CodeBlock code={turn.text} title="Result" width="100%" isWrapped maxHeight={320} />
      </VStack>
    ),
  };
}

function Message({turn}: {turn: MessageTurn}) {
  switch (turn.kind) {
    case 'failed':
      return (
        <ChatMessage sender="system">
          <Banner status="error" collapsible={false} title={turn.text} />
        </ChatMessage>
      );
    case 'user':
    case 'agent': {
      const isUser = turn.kind === 'user';
      return (
        <ChatMessage sender={isUser ? 'user' : 'assistant'} name={isUser ? 'Customer (simulated)' : 'Agent'}>
          <ChatMessageBubble variant={isUser ? 'filled' : 'ghost'}>
            <Paragraphs text={turn.text} />
          </ChatMessageBubble>
        </ChatMessage>
      );
    }
    default:
      return turn.kind satisfies never;
  }
}

function Conversation({turns}: {turns: Turn[]}) {
  return (
    <VStack gap={4}>
      {toBlocks(turns).map(block => {
        switch (block.kind) {
          case 'message':
            return <Message key={block.index} turn={block.turn} />;
          case 'tools':
            return (
              <ChatMessage key={block.index} sender="assistant" name="Agent tools">
                <ChatToolCalls
                  calls={block.turns.map((t, i) => toolCall(t, block.index + i))}
                  defaultIsExpanded={block.turns.length > 1}
                />
              </ChatMessage>
            );
          default:
            return block satisfies never;
        }
      })}
    </VStack>
  );
}

function Checks({checks}: {checks: NonNullable<EpisodeData['checks']>}) {
  if (checks.failed.length === 0) {
    return (
      <Banner
        status="success"
        collapsible={false}
        title={`All ${String(checks.total)} tool-call checks passed`}
        description="Diagnostic only: checks explain a result, they never change it."
      />
    );
  }
  return (
    <Banner
      status="warning"
      collapsible={false}
      title={`${String(checks.failed.length)} of ${String(checks.total)} tool-call checks failed`}
      description="Diagnostic only: checks explain a result, they never change it.">
      <List hasDividers density="compact">
        {checks.failed.map(check => (
          <Item
            key={check.assertion_id}
            label={<Text type="code">{check.assertion_id}</Text>}
            description={`Expected ${check.expected}; got ${check.actual}`}
          />
        ))}
      </List>
    </Banner>
  );
}

export function EpisodePage({data}: {data: EpisodeData}) {
  const {episode} = data;
  return (
    <Layout
      height="auto"
      contentWidth={880}
      content={
        <LayoutContent role="main" padding={0}>
          <VStack padding={6} gap={8}>
            <VStack gap={4}>
              <Link href="../index.html">← All results</Link>
              <Heading level={1}>
                {episode.domain}/{episode.task_id}, trial {episode.trial}
              </Heading>
              <MetadataList columns="multi" orientation="vertical" label={{position: 'top'}}>
                <MetadataListItem label="Result">
                  <HStack gap={1.5} vAlign="center">
                    <StatusDot
                      variant={episode.succeeded ? 'success' : 'error'}
                      label={episode.succeeded ? 'passed' : 'failed'}
                    />
                    <Text weight="medium">{episode.succeeded ? 'Passed' : 'Failed'}</Text>
                  </HStack>
                </MetadataListItem>
                <MetadataListItem label="Reward">
                  <Text hasTabularNumbers>
                    {episode.reward ?? 'none (did not finish)'}
                  </Text>
                </MetadataListItem>
                <MetadataListItem label="Config">
                  <Text type="code">{episode.config}</Text>
                </MetadataListItem>
                <MetadataListItem label="Run">
                  <Text type="code">{episode.run_id}</Text>
                </MetadataListItem>
              </MetadataList>
            </VStack>

            {data.checks !== null ? <Checks checks={data.checks} /> : null}

            <VStack gap={4}>
              <Heading level={2}>Conversation</Heading>
              <Conversation turns={data.turns} />
            </VStack>
          </VStack>
        </LayoutContent>
      }
    />
  );
}
