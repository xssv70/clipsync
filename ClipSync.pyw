import sys
import os

# Добавляем папку App в путь импортов
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'App'))

from app import main

if __name__ == '__main__':
    main()
