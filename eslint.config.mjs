import js from "@eslint/js";
import globals from "globals";

export default [
    { ignores: ["**/static/lib/**", "node_modules/**"] },
    {
        files: ["**/*.js", "**/*.mjs"],
        ...js.configs.recommended,
        languageOptions: {
            ecmaVersion: 2022,
            sourceType: "module",
            globals: { ...globals.browser, odoo: "readonly" },
        },
        rules: {
            ...js.configs.recommended.rules,
            "no-unused-vars": ["error", { args: "none" }],
            "no-duplicate-imports": "error",
            "no-restricted-syntax": [
                "error",
                {
                    selector: "CallExpression[callee.name='useEffect'][arguments.length>1]",
                    message: "Owl 3 ignores dependency arguments. Read signals in the callback or use useOnChange.",
                },
                {
                    selector: "CallExpression[callee.name='useEffect'] > :function:first-child[params.length>0]",
                    message: "Owl 3 calls useEffect without callback arguments.",
                },
            ],
            "no-restricted-imports": ["error", {
                paths: [{ name: "web_tour.tour", message: "Register tours through @web/core/registry in Odoo 20." }],
            }],
        },
    },
];
