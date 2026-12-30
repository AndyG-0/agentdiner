import js from "@eslint/js";
import {defineConfig, globalIgnores} from "eslint/config";
import reactHooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

const html = "Server text goes in as text, never as HTML.";

export default defineConfig(
  globalIgnores(["src/api/schema.d.ts"]),
  {
    files: ["**/*.{js,ts,tsx}"],
    extends: [js.configs.recommended, tseslint.configs.recommended, reactHooks.configs.flat.recommended],
    rules: {
      "no-restricted-syntax": ["error",
        {selector: "JSXAttribute[name.name='dangerouslySetInnerHTML']", message: html},
        {selector: "Property[key.name='dangerouslySetInnerHTML']", message: html},
        {selector: "MemberExpression[property.name=/^(innerHTML|outerHTML|insertAdjacentHTML|srcdoc)$/]", message: html},
      ],
    },
  },
);
