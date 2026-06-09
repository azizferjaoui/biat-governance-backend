import os
import shutil
import pika
import json
from git import Repo  # pip install GitPython

class BIATGitCloner:
    def __init__(self, rabbit_host='localhost'):
        # Connexion à RabbitMQ
        self.connection = pika.BlockingConnection(pika.ConnectionParameters(host=rabbit_host))
        self.channel = self.connection.channel()
        self.channel.queue_declare(queue='spec.submitted')
        self.temp_dir = "./temp_git_clone"

    def process_repo(self, repo_url):
        """Clone un dépôt distant et envoie les APIs à la validation"""
        # 1. Nettoyage si le dossier existe déjà
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir)

        print(f" [*] Clonage du dépôt : {repo_url}...")
        
        # 2. Clonage direct depuis GitHub/GitLab
        Repo.clone_from(repo_url, self.temp_dir)

        # 3. Scan des fichiers OpenAPI
        for root, dirs, files in os.walk(self.temp_dir):
            for file in files:
                if file.endswith(('.yaml', '.yml', '.json')):
                    file_path = os.path.join(root, file)
                    with open(file_path, 'r', encoding='utf-8') as f:
                        content = f.read()
                    
                    # Envoi vers le Validation Worker
                    message = {"specId": file, "version": "Git-Auto", "content": content}
                    self.channel.basic_publish(exchange='', routing_key='spec.submitted', body=json.dumps(message))
                    print(f" [OK] API détectée et envoyée : {file}")

        # 4. Nettoyage final
        shutil.rmtree(self.temp_dir)
        print(" [v] Scan terminé et dossier temporaire nettoyé.")

if __name__ == "__main__":
    cloner = BIATGitCloner()
    # Test avec un repo public (tu peux mettre n'importe quel lien GitLab/GitHub ici)
    cloner.process_repo("https://github.com/OAI/OpenAPI-Specification")