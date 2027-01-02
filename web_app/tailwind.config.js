/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  darkMode: 'media',
  theme: {
    extend: {
      colors: {
        brand: {
          50: '#fff5f8',
          100: '#ffe4ef',
          200: '#ffc8df',
          300: '#ff9fc7',
          400: '#fb6fa9',
          500: '#ef4b8f',
          600: '#d93476',
          700: '#b6245e',
          800: '#921f4f',
          900: '#771d44',
        },
      },
      fontFamily: {
        sans: [
          '-apple-system',
          'BlinkMacSystemFont',
          'Segoe UI',
          'PingFang SC',
          'Hiragino Sans GB',
          'Microsoft YaHei',
          'sans-serif',
        ],
      },
      boxShadow: {
        panel: '0 12px 40px -18px rgba(15, 23, 42, 0.35)',
      },
    },
  },
  plugins: [],
}
