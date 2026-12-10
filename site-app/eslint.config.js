// Strict, type-aware linting for the results site. `strictTypeChecked` plus an exhaustive
// switch over every union: a new variant must be handled, never silently skipped by `default`.
import tseslint from 'typescript-eslint';

export default tseslint.config(
  {ignores: ['node_modules', 'src/astryx-themes.js', 'eslint.config.js', 'vite.config.ts']},
  ...tseslint.configs.strictTypeChecked,
  ...tseslint.configs.stylisticTypeChecked,
  {
    languageOptions: {parserOptions: {projectService: true, tsconfigRootDir: import.meta.dirname}},
    rules: {
      '@typescript-eslint/switch-exhaustiveness-check': [
        'error',
        {considerDefaultExhaustiveForUnions: false, allowDefaultCaseForExhaustiveSwitch: true},
      ],
      '@typescript-eslint/consistent-type-assertions': ['error', {assertionStyle: 'never'}],
      // Unions and shapes are both written as `type`, one way for both.
      '@typescript-eslint/consistent-type-definitions': ['error', 'type'],
    },
  },
);
